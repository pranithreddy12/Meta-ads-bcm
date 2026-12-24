"""Migration helper. Every tenant table goes through this."""

from alembic import op

CURRENT_TENANT = "nullif(current_setting('app.tenant_id', true), '')::uuid"


def enable_rls(table: str, grants: str, column: str = "tenant_id") -> None:
    op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY tenant_isolation ON {table} "
        f"USING ({column} = {CURRENT_TENANT}) WITH CHECK ({column} = {CURRENT_TENANT})"
    )
    op.execute(f"GRANT {grants} ON {table} TO platform_app")


def tenant_key(table: str, column: str, parent: str) -> None:
    """Makes `table.column` able to point only at a row of the same tenant. Foreign key checks
    ignore row security, so a plain key would let one tenant hang rows from another's."""
    op.execute(f"CREATE UNIQUE INDEX IF NOT EXISTS {parent}_tenant_key ON {parent} (tenant_id, id)")
    name = f"{table}_{column}_fkey"
    op.execute(
        f"ALTER TABLE {table} DROP CONSTRAINT {name}, ADD CONSTRAINT {name} "
        f"FOREIGN KEY (tenant_id, {column}) REFERENCES {parent} (tenant_id, id) ON DELETE CASCADE"
    )
