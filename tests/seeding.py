"""Puts one row into every tenant table, read from the database's own catalogue, so a table
added later is covered without anyone remembering to."""

import json
import re
from datetime import UTC, date, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import text

from core.db import Sessions

MARK = "other-tenants-secret"
# Where a column's check constraint needs more than its first allowed value.
FIXED: dict[tuple[str, str], Any] = {
    ("kill_switches", "scope"): "tenant",
    ("product_installs", "product_key"): "meta_ads",
    ("findings", "expires_on"): date(2100, 1, 1),  # an expired one is hidden from everybody
}
# Has a tenant_id but no row security: it is how a Meta Page finds its tenant.
ROUTING = {"webhook_routes"}

COLUMNS = text(
    "SELECT c.relname, a.attname, format_type(a.atttypid, a.atttypmod), a.attnotnull, a.atthasdef, "
    "a.attidentity <> '' FROM pg_class c JOIN pg_attribute a ON a.attrelid = c.oid "
    "WHERE c.relkind IN ('r', 'p') AND c.relnamespace = 'public'::regnamespace "
    "AND a.attnum > 0 AND NOT a.attisdropped ORDER BY c.relname, a.attnum"
)
LINKS = text(
    "SELECT c.conrelid::regclass::text, c.confrelid::regclass::text, "
    "(SELECT array_agg(a.attname ORDER BY k.n) FROM unnest(c.conkey) WITH ORDINALITY k(num, n) "
    "JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = k.num) "
    "FROM pg_constraint c WHERE c.contype = 'f' "
    "AND c.connamespace = 'public'::regnamespace"
)
CHECKS = text(
    "SELECT conrelid::regclass::text, pg_get_constraintdef(oid) FROM pg_constraint "
    "WHERE contype = 'c' AND connamespace = 'public'::regnamespace"
)


class Catalogue:
    def __init__(self) -> None:
        self.columns: dict[str, list[tuple[str, str, bool]]] = {}  # name, type, must be given
        self.tables: list[str] = []  # tenant tables, parents first
        self.links: list[tuple[str, str, str]] = []  # child, column, tenant parent
        self.allowed: dict[tuple[str, str], str] = {}

    @classmethod
    async def read(cls, admin: Sessions) -> "Catalogue":
        made = cls()
        async with admin() as session:
            for table, name, kind, required, default, identity in await session.execute(COLUMNS):
                made.columns.setdefault(table, []).append(
                    (name, kind, required and not default and not identity)
                )
            keys = list(await session.execute(LINKS))
            checks = list(await session.execute(CHECKS))
        tenant = {t for t, cs in made.columns.items() if any(c[0] == "tenant_id" for c in cs)}
        tenant -= ROUTING
        for child, parent, columns in keys:
            if child in tenant and parent in tenant:
                [column] = [c for c in columns if c != "tenant_id"]
                made.links.append((child, column, parent))
        for table, definition in checks:
            if found := re.search(r"\(?(\w+) = ANY \(ARRAY\['([^']*)'", definition):
                made.allowed[(table, found[1])] = found[2]

        def add(table: str) -> None:
            if table not in made.tables:
                for child, _, parent in made.links:
                    if child == table and parent != table:
                        add(parent)
                made.tables.append(table)

        for table in sorted(tenant):
            add(table)
        return made

    def row(self, table: str, tenant: UUID, parents: dict[str, Any]) -> dict[str, Any]:
        """`parents` maps a table to the id of the row to point at."""
        points = {column: parent for child, column, parent in self.links if child == table}
        row: dict[str, Any] = {"tenant_id": tenant}
        for name, kind, required in self.columns[table]:
            if name in points and points[name] in parents:
                row[name] = parents[points[name]]
            elif required and name != "tenant_id":
                row[name] = FIXED.get((table, name)) or self.allowed.get((table, name))
                if row[name] is None:
                    row[name] = value(kind)
        return row

    def insert(self, table: str, row: dict[str, Any]) -> tuple[Any, dict[str, Any]]:
        kinds = {name: kind for name, kind, _ in self.columns[table]}
        holes = ", ".join(f"CAST(:{c} AS {kinds[c]})" for c in row)
        return text(f"INSERT INTO {table} ({', '.join(row)}) VALUES ({holes})"), row


def value(kind: str) -> Any:
    now = datetime.now(UTC)
    return {
        "text": MARK,
        "jsonb": json.dumps({"mark": MARK}),
        "uuid": UUID(int=7),
        "bytea": MARK.encode(),
        "integer": 1,
        "bigint": 1,
        "numeric": 1,
        "boolean": False,
        "date": now.date(),
        "timestamp with time zone": now,
        "character(3)": "AUD",
    }[kind]


async def seed(admin: Sessions, catalogue: Catalogue, tenant: UUID) -> dict[str, Any]:
    """One row in every tenant table that does not have one. Returns table -> id."""
    ids: dict[str, Any] = {}
    async with admin() as session, session.begin():
        for table in catalogue.tables:
            has_id = any(c[0] == "id" for c in catalogue.columns[table])
            found = (
                await session.execute(
                    text(f"SELECT {'id' if has_id else '1'} FROM {table} WHERE tenant_id = :t"),
                    {"t": tenant},
                )
            ).first()
            if found is None:
                statement, row = catalogue.insert(table, catalogue.row(table, tenant, ids))
                if has_id:
                    statement = text(f"{statement} RETURNING id")
                result = await session.execute(statement, row)
                found = result.first() if has_id else (1,)
            assert found is not None, table
            ids[table] = found[0]
    return ids


async def snapshot(admin: Sessions, catalogue: Catalogue, tenant: UUID) -> dict[str, list[str]]:
    async with admin() as session:
        return {
            table: sorted(
                str(r[0])
                for r in await session.execute(
                    text(f"SELECT t::text FROM {table} t WHERE tenant_id = :t"), {"t": tenant}
                )
            )
            for table in catalogue.tables
        }
