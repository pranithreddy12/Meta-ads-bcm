"""Monthly plans: what was worked out, the options written and the one the client picked.
Forward only."""

from alembic import op

from core.rls import enable_rls

revision = "meta_ads_0014"
down_revision = "meta_ads_0013"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "CREATE TABLE strategies (id uuid PRIMARY KEY DEFAULT gen_random_uuid(), "
        "created_at timestamptz NOT NULL DEFAULT now(), "
        "tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE, "
        "month date NOT NULL, "  # its first day, where the client is
        "status text NOT NULL DEFAULT 'requested' "
        "CHECK (status IN ('requested', 'working', 'ready', 'failed')), "
        "error text, "
        # What the client gave us that the plan rests on. If it changes, the plan is out of date.
        "basis jsonb, "
        # The target and how it was worked out, the options, and copies of the sources they cite.
        "content jsonb, "
        "chosen int, chosen_by text, chosen_at timestamptz)"
    )
    enable_rls(
        "strategies",
        "SELECT, INSERT, UPDATE (status, error, basis, content, chosen, chosen_by, chosen_at)",
    )
