"""What came of a recommendation, and tests of new ads beside the old ones. Forward only."""

from alembic import op

from core.rls import enable_rls, tenant_key

revision = "meta_ads_0017"
down_revision = "meta_ads_0016"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE changes ADD COLUMN applied_at timestamptz")
    op.execute("GRANT UPDATE (applied_at) ON changes TO platform_app")
    op.execute("ALTER TABLE ad_additions ADD COLUMN live_at timestamptz")
    op.execute("GRANT UPDATE (live_at) ON ad_additions TO platform_app")
    op.execute(
        "ALTER TABLE recommendations "
        "ADD COLUMN verdict text CHECK (verdict IN ('better', 'worse', 'unclear')), "
        "ADD COLUMN result jsonb, ADD COLUMN judged_on date"
    )
    op.execute("GRANT UPDATE (verdict, result, judged_on) ON recommendations TO platform_app")
    op.execute(
        "CREATE TABLE experiments (id uuid PRIMARY KEY DEFAULT gen_random_uuid(), "
        "created_at timestamptz NOT NULL DEFAULT now(), "
        "tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE, "
        "recommendation_id uuid NOT NULL UNIQUE REFERENCES recommendations(id), "
        "launch_id uuid NOT NULL REFERENCES launches(id), "
        # Fixed before it starts, so nobody can move the goalposts.
        "hypothesis text NOT NULL, "
        "change text NOT NULL CHECK (change IN ('message', 'offer', 'form')), "
        "measure text NOT NULL CHECK (measure IN ('cost_per_lead', 'cost_per_qualified')), "
        "old_ads jsonb NOT NULL, "
        "budget bigint NOT NULL, "  # the most the new ads spend, out of the campaign's own budget
        "max_days int NOT NULL, "
        "status text NOT NULL DEFAULT 'planned' "
        "CHECK (status IN ('planned', 'running', 'done', 'dropped')), "
        "started_on date, ended_on date, "
        "winner text CHECK (winner IN ('new', 'old', 'none')), result jsonb)"
    )
    for column, parent in (
        ("recommendation_id", "recommendations"),
        ("launch_id", "launches"),
    ):
        tenant_key("experiments", column, parent)
    enable_rls(
        "experiments",
        "SELECT, INSERT, UPDATE (status, started_on, ended_on, winner, result)",
    )
