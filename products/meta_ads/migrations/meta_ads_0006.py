"""Keys between tenant tables include the tenant. Forward only."""

from core.rls import tenant_key

revision = "meta_ads_0006"
down_revision = "meta_ads_0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for table, column, parent in (
        ("changes", "decision_id", "decisions"),
        ("creatives", "plan_id", "ad_plans"),
        ("desired_objects", "launch_id", "launches"),
        ("launches", "plan_id", "ad_plans"),
    ):
        tenant_key(table, column, parent)
