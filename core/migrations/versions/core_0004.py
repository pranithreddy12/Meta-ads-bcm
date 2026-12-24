"""Where a lead came from, and the watchdog role. Forward only."""

from alembic import op

revision = "core_0004"
down_revision = "core_0003"
branch_labels = None
depends_on = None

def upgrade() -> None:
    op.execute("ALTER TABLE leads ADD COLUMN ad_external_id text")
    # The watchdog: find accounts across tenants, then read within one. It writes only audit rows.
    op.execute(
        "DO $$ BEGIN IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'platform_watchdog') "
        "THEN CREATE ROLE platform_watchdog NOLOGIN NOSUPERUSER NOBYPASSRLS; END IF; END $$"
    )
    op.execute("GRANT USAGE ON SCHEMA public TO platform_watchdog")
    op.execute(
        "GRANT SELECT ON connections, mandates, kill_switches, audit_log TO platform_watchdog"
    )
    op.execute("GRANT INSERT ON audit_log TO platform_watchdog")
    op.execute("CREATE POLICY watchdog ON connections FOR SELECT TO platform_watchdog USING (true)")
