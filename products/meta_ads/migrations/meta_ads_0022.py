"""The brain's turns: what woke it, the step it picked and why. Forward only."""

from alembic import op

from core.rls import enable_rls

revision = "meta_ads_0022"
down_revision = "meta_ads_0021"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "CREATE TABLE brain_turns (id uuid PRIMARY KEY DEFAULT gen_random_uuid(), "
        "created_at timestamptz NOT NULL DEFAULT now(), "
        "tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE, "
        "woke text NOT NULL, "
        "status text NOT NULL DEFAULT 'wanted' "
        "CHECK (status IN ('wanted', 'working', 'done', 'failed')), "
        "step text, reason text, error text, content jsonb)"
    )
    enable_rls("brain_turns", "SELECT, INSERT, UPDATE (status, step, reason, error, content)")
