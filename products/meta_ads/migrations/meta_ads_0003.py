"""Launches and desired state. Forward only."""

from alembic import op

from core.rls import enable_rls

revision = "meta_ads_0003"
down_revision = "meta_ads_0002"
branch_labels = None
depends_on = None

HEAD = (
    "id uuid PRIMARY KEY DEFAULT gen_random_uuid(), "
    "created_at timestamptz NOT NULL DEFAULT now(), "
    "tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE"
)


def upgrade() -> None:
    op.execute("ALTER TABLE ad_accounts ADD COLUMN consecutive_errors int NOT NULL DEFAULT 0")
    op.execute(
        f"CREATE TABLE launches ({HEAD}, "
        "plan_id uuid NOT NULL REFERENCES ad_plans(id) ON DELETE CASCADE, "
        "account_id text NOT NULL, campaign_name text NOT NULL, offer text NOT NULL, "
        "locations jsonb NOT NULL, daily_budget bigint NOT NULL CHECK (daily_budget > 0), "
        "mandate_version int NOT NULL, approved_hash text NOT NULL, approved_by text NOT NULL, "
        "status text NOT NULL DEFAULT 'requested' "
        "CHECK (status IN ('requested', 'live', 'blocked', 'mismatch', 'failed')), "
        "error text, not_before timestamptz NOT NULL DEFAULT now())"
    )
    # One plan is never launching or live twice.
    op.execute(
        "CREATE UNIQUE INDEX one_open_launch ON launches (plan_id) "
        "WHERE status IN ('requested', 'live')"
    )
    enable_rls("launches", "SELECT, INSERT, UPDATE (status, error, not_before)")
    op.execute(
        f"CREATE TABLE desired_objects ({HEAD}, "
        "launch_id uuid NOT NULL REFERENCES launches(id) ON DELETE CASCADE, seq int NOT NULL, "
        "kind text NOT NULL, name text NOT NULL, spec jsonb NOT NULL, meta_id text, "
        "drift jsonb, UNIQUE (launch_id, seq), UNIQUE (tenant_id, name))"
    )
    enable_rls("desired_objects", "SELECT, INSERT, UPDATE (meta_id, drift)")
