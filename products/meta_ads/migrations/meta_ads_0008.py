"""What the operator console may see and change of the ad tables. Forward only."""

from alembic import op

revision = "meta_ads_0008"
down_revision = "meta_ads_0007"
branch_labels = None
depends_on = "core_0008"


def upgrade() -> None:
    for table, grants, command in (
        (
            "ad_accounts",
            "SELECT (tenant_id, status, consecutive_errors, last_synced_at), "
            "UPDATE (consecutive_errors)",
            "ALL",
        ),
        ("launches", "SELECT (tenant_id, status)", "SELECT"),
        ("changes", "SELECT (tenant_id, status)", "SELECT"),
    ):
        op.execute(f"GRANT {grants} ON {table} TO platform_console")
        check = "" if command == "SELECT" else " WITH CHECK (true)"
        op.execute(
            f"CREATE POLICY console ON {table} FOR {command} TO platform_console "
            f"USING (true){check}"
        )
