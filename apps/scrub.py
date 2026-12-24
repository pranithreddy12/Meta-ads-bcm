"""Removes secrets from rows written before core/db.py did it. Uses DATABASE_URL_MIGRATOR.

python -m apps.scrub      prints how many values changed, never the values."""

import asyncio
import os

from sqlalchemy import text

from core.db import Sessions, make_sessions
from core.redact import redact


async def scrub(admin: Sessions) -> dict[str, int]:
    changed: dict[str, int] = {}
    async with admin() as session, session.begin():
        columns = (
            await session.execute(
                text(
                    "SELECT c.table_name, c.column_name, c.data_type FROM "
                    "information_schema.columns c JOIN information_schema.tables t "
                    "USING (table_schema, table_name) WHERE c.table_schema = 'public' "
                    "AND t.table_type = 'BASE TABLE' AND c.data_type IN ('text', 'jsonb')"
                )
            )
        ).all()
        for table, column, kind in columns:  # names come from the catalogue, not from users
            rows = await session.execute(
                text(f'SELECT ctid::text, "{column}"::text FROM "{table}"')
            )
            for ctid, value in rows.all():
                clean = value and redact(value)
                if clean == value:
                    continue
                await session.execute(
                    text(
                        f'UPDATE "{table}" SET "{column}" = CAST(:v AS {kind}) '
                        "WHERE ctid = CAST(CAST(:c AS text) AS tid)"
                    ),
                    {"v": clean, "c": ctid},
                )
                changed[f"{table}.{column}"] = changed.get(f"{table}.{column}", 0) + 1
    return changed


def main() -> None:
    found = asyncio.run(scrub(make_sessions(os.environ["DATABASE_URL_MIGRATOR"])))
    print(found or "nothing to clean")


if __name__ == "__main__":
    main()
