"""The operator console's role, and billing. Forward only."""

from alembic import op

from core.rls import enable_rls

revision = "core_0008"
down_revision = "core_0007"
branch_labels = None
depends_on = None

ROW = (
    "id uuid PRIMARY KEY DEFAULT gen_random_uuid(), created_at timestamptz NOT NULL DEFAULT "
    "now(), tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE"
)


def see(table: str, grants: str, command: str = "SELECT") -> None:
    """Every tenant's rows, for the console only, and only what it is granted."""
    op.execute(f"GRANT {grants} ON {table} TO platform_console")
    check = "" if command == "SELECT" else " WITH CHECK (true)"
    op.execute(
        f"CREATE POLICY console ON {table} FOR {command} TO platform_console "
        f"USING (true){check}"
    )


def upgrade() -> None:
    op.execute(
        "DO $$ BEGIN IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'platform_console') "
        "THEN CREATE ROLE platform_console NOLOGIN NOSUPERUSER NOBYPASSRLS; END IF; END $$"
    )
    op.execute("GRANT USAGE ON SCHEMA public TO platform_console")
    op.execute(
        f"CREATE TABLE subscriptions ({ROW}, plan text NOT NULL, started_on date NOT NULL, "
        "status text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'cancelled')), "
        "UNIQUE (tenant_id))"
    )
    op.execute(
        f"CREATE TABLE invoices ({ROW}, item text NOT NULL, amount_minor bigint NOT NULL, "
        "currency text NOT NULL, due date NOT NULL, paid_at timestamptz, "
        "status text NOT NULL DEFAULT 'due' CHECK (status IN ('due', 'paid', 'void')), "
        "UNIQUE (tenant_id, item))"
    )
    for table in ("subscriptions", "invoices"):
        enable_rls(table, "SELECT")
        see(table, "SELECT, INSERT, UPDATE", "ALL")
    see("tenants", "SELECT (id, name, timezone, currency, status)")
    see("product_installs", "SELECT, UPDATE (mode)", "ALL")
    see("kill_switches", "SELECT, INSERT, UPDATE (active)", "ALL")
    see("dead_letters", "SELECT (tenant_id, created_at)")
    see("llm_usage", "SELECT (tenant_id, created_at, reserved, actual)")
    see("webhook_routes", "SELECT, INSERT", "ALL")
    op.execute("GRANT INSERT ON audit_log TO platform_console")
