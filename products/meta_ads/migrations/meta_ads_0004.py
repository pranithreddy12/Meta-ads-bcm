"""Changes the optimiser wants to make. Forward only."""

from alembic import op

from core.rls import enable_rls

revision = "meta_ads_0004"
down_revision = "meta_ads_0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "CREATE TABLE changes (id uuid PRIMARY KEY DEFAULT gen_random_uuid(), "
        "created_at timestamptz NOT NULL DEFAULT now(), "
        "tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE, "
        "decision_id uuid NOT NULL UNIQUE REFERENCES decisions(id) ON DELETE CASCADE, "
        "account_id text NOT NULL, action jsonb NOT NULL, before bigint, summary text NOT NULL, "
        "status text NOT NULL CHECK (status IN ('pending', 'approved', 'applied', 'rejected', "
        "'blocked', 'stale', 'failed', 'expired')), "
        "approved_by text, approved_hash text, error text, "
        "not_before timestamptz NOT NULL DEFAULT '-infinity', expires_at timestamptz NOT NULL)"
    )
    enable_rls("changes", "SELECT, INSERT, UPDATE (status, approved_by, approved_hash, "
                          "error, not_before)")
    op.execute("GRANT UPDATE (spec) ON desired_objects TO platform_app")
