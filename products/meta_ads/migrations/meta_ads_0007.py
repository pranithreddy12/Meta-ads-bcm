"""Lead stages waiting to be sent back to Meta. Forward only."""

from alembic import op

from core.rls import enable_rls, tenant_key

revision = "meta_ads_0007"
down_revision = "meta_ads_0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "CREATE TABLE crm_events (id uuid PRIMARY KEY DEFAULT gen_random_uuid(), "
        "created_at timestamptz NOT NULL DEFAULT now(), "
        "tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE, "
        "lead_id uuid NOT NULL REFERENCES leads(id) ON DELETE CASCADE, "
        "meta_lead_id text NOT NULL, stage text NOT NULL, event_time timestamptz NOT NULL, "
        "status text NOT NULL DEFAULT 'pending' "
        "CHECK (status IN ('pending', 'sent', 'expired')), "
        "UNIQUE (tenant_id, lead_id, stage))"
    )
    tenant_key("crm_events", "lead_id", "leads")
    enable_rls("crm_events", "SELECT, INSERT, UPDATE")
