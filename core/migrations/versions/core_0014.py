"""The area a mandate covers, when it is less than a country. Forward only."""

from alembic import op

revision = "core_0014"
down_revision = "core_0013"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE mandates ADD COLUMN area jsonb")
