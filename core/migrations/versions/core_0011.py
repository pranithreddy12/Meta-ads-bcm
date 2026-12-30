"""Why a lead was lost and what a won one was worth. Forward only."""

from alembic import op

revision = "core_0011"
down_revision = "core_0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE lead_stages ADD COLUMN reason text, ADD COLUMN value_minor bigint")
