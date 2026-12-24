"""Ad plans and creatives. Forward only."""

from alembic import op

from core.rls import enable_rls

revision = "meta_ads_0002"
down_revision = "meta_ads_0001"
branch_labels = None
depends_on = "core_0005"

HEAD = (
    "id uuid PRIMARY KEY DEFAULT gen_random_uuid(), "
    "created_at timestamptz NOT NULL DEFAULT now(), "
    "tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE"
)


def upgrade() -> None:
    op.execute(
        f"CREATE TABLE ad_plans ({HEAD}, ads int NOT NULL CHECK (ads BETWEEN 1 AND 10), "
        "status text NOT NULL DEFAULT 'requested' "
        "CHECK (status IN ('requested', 'working', 'ready', 'failed')), "
        "error text, content jsonb)"
    )
    enable_rls("ad_plans", "SELECT, INSERT, UPDATE (status, error, content)")
    op.execute(
        f"CREATE TABLE creatives ({HEAD}, "
        "plan_id uuid NOT NULL REFERENCES ad_plans(id) ON DELETE CASCADE, "
        "content jsonb NOT NULL, verdict text NOT NULL CHECK (verdict IN ('pass', 'fix', "
        "'block')), reasons jsonb NOT NULL, image_key text)"
    )
    enable_rls("creatives", "SELECT, INSERT")
