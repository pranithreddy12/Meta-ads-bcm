"""Gaps found in the audit: billing after a cancellation. Forward only."""

from alembic import op

revision = "core_0010"
down_revision = "core_0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE subscriptions ADD COLUMN months_before int NOT NULL DEFAULT 0")
