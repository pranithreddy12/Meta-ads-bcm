"""The operator reviews the optimiser's decisions. Forward only."""

from alembic import op

revision = "meta_ads_0010"
down_revision = "meta_ads_0009"
branch_labels = None
depends_on = "core_0010"


def upgrade() -> None:
    op.execute(
        "GRANT SELECT (tenant_id, created_at, rule, target, reason, mode) "
        "ON decisions TO platform_console"
    )
    op.execute("CREATE POLICY console ON decisions FOR SELECT TO platform_console USING (true)")
