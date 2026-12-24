from alembic import op

from core.rls import enable_rls

revision = "dummy_0001"
down_revision = None
branch_labels = ("dummy",)
depends_on = "core_0001"


def upgrade() -> None:
    op.execute(
        "CREATE TABLE dummy_notes (id uuid PRIMARY KEY DEFAULT gen_random_uuid(), "
        "tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE, note text NOT NULL)"
    )
    enable_rls("dummy_notes", "SELECT, INSERT")
