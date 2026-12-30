"""What the weekly look at an account found, and what it recommends. A log: nothing reads these
rows to change an ad. Forward only."""

from alembic import op

from core.rls import enable_rls, tenant_key

revision = "meta_ads_0015"
down_revision = "meta_ads_0014"
branch_labels = None
depends_on = None

BASE = (
    "id uuid PRIMARY KEY DEFAULT gen_random_uuid(), "
    "created_at timestamptz NOT NULL DEFAULT now(), "
    "tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE, "
)


def upgrade() -> None:
    op.execute(
        f"CREATE TABLE diagnoses ({BASE}"
        "week date NOT NULL, "  # its Monday, where the client is
        "status text NOT NULL DEFAULT 'requested' "
        "CHECK (status IN ('requested', 'working', 'ready', 'failed')), "
        "error text, "
        # Ours, and the one picked from those the figures leave open. Null: nobody picked.
        "code_cause text, cause text, "
        "content jsonb)"  # every figure, each step of the path, the explanation
    )
    enable_rls("diagnoses", "SELECT, INSERT, UPDATE (status, error, code_cause, cause, content)")
    op.execute(
        f"CREATE TABLE recommendations ({BASE}"
        "diagnosis_id uuid NOT NULL REFERENCES diagnoses(id), "
        "action text NOT NULL, content jsonb NOT NULL, "
        "allowed boolean, "  # would the safety checks let it through? Null: not theirs to judge
        "answer text CHECK (answer IN ('agree', 'disagree')), "
        "answered_by text, answered_at timestamptz)"
    )
    tenant_key("recommendations", "diagnosis_id", "diagnoses")
    enable_rls("recommendations", "SELECT, INSERT, UPDATE (answer, answered_by, answered_at)")
