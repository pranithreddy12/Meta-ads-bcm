"""Acting on a recommendation: the changes and new ads it led to. Forward only."""

from alembic import op

from core.rls import enable_rls, tenant_key

revision = "meta_ads_0016"
down_revision = "meta_ads_0015"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE ad_plans ADD COLUMN brief jsonb")  # {"offer", "idea"}
    op.execute(
        "ALTER TABLE recommendations ADD COLUMN acted_at timestamptz, ADD COLUMN acted_by text, "
        "ADD COLUMN stopped jsonb"  # why autopilot left it alone
    )
    op.execute("GRANT UPDATE (acted_at, acted_by, stopped) ON recommendations TO platform_app")
    op.execute(
        "ALTER TABLE changes ADD COLUMN recommendation_id uuid REFERENCES recommendations(id), "
        "ADD COLUMN needs uuid REFERENCES changes(id)"  # done only after that one is
    )
    tenant_key("changes", "recommendation_id", "recommendations")
    tenant_key("changes", "needs", "changes")
    # New ads for an ad set that already runs.
    op.execute(
        "CREATE TABLE ad_additions (id uuid PRIMARY KEY DEFAULT gen_random_uuid(), "
        "created_at timestamptz NOT NULL DEFAULT now(), "
        "tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE, "
        "recommendation_id uuid NOT NULL UNIQUE REFERENCES recommendations(id), "
        "launch_id uuid NOT NULL REFERENCES launches(id), "
        "plan_id uuid REFERENCES ad_plans(id), "  # null: the same ads with another form
        "requested_by text NOT NULL, offer text NOT NULL, "
        "questions jsonb, "  # a new form
        "replaces jsonb NOT NULL DEFAULT '[]', "  # ads to pause once the new ones run
        # What was approved, as a launch has it.
        "creatives jsonb, mandate_version int, daily_budget bigint, "
        "approved_hash text, approved_by text, "
        "status text NOT NULL CHECK (status IN ('writing', 'waiting', 'approved', 'replacing', "
        "'live', 'rejected', 'blocked', 'failed')), "
        "error text, not_before timestamptz NOT NULL DEFAULT '-infinity')"
    )
    for column, parent in (
        ("recommendation_id", "recommendations"),
        ("launch_id", "launches"),
        ("plan_id", "ad_plans"),
    ):
        tenant_key("ad_additions", column, parent)
    enable_rls(
        "ad_additions",
        "SELECT, INSERT, UPDATE (creatives, mandate_version, daily_budget, approved_hash, "
        "approved_by, status, error, not_before)",
    )
