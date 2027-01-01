"""The area a launch was approved for, when it is less than a country. Forward only."""

from alembic import op

revision = "meta_ads_0025"
down_revision = "meta_ads_0024"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE launches ADD COLUMN area jsonb")
