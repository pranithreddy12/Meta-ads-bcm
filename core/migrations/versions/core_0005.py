"""AI budget ledger. Forward only."""

from alembic import op

from core.rls import enable_rls

revision = "core_0005"
down_revision = "core_0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "CREATE TABLE llm_usage (id uuid PRIMARY KEY DEFAULT gen_random_uuid(), "
        "created_at timestamptz NOT NULL DEFAULT now(), "
        "tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE, "
        "purpose text NOT NULL, model text NOT NULL, reserved bigint NOT NULL, actual bigint, "
        "input_tokens int, output_tokens int)"
    )
    enable_rls("llm_usage", "SELECT, INSERT, UPDATE (model, actual, input_tokens, output_tokens)")
