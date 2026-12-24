"""The operator can switch off a product or an ad account platform-wide. Forward only."""

from alembic import op

revision = "core_0007"
down_revision = "core_0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE kill_switches DROP CONSTRAINT kill_switches_check")
    op.execute(
        "ALTER TABLE kill_switches ADD CONSTRAINT kill_switches_check CHECK ("
        "(scope <> 'global' OR tenant_id IS NULL) AND (scope <> 'tenant' OR tenant_id IS NOT NULL)"
        " AND (tenant_id IS NOT NULL OR by_operator))"
    )
