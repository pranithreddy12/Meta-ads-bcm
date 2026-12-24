"""Reach and clicks of each ad over the last 7 days, as Meta counts them. Forward only."""

from alembic import op

revision = "meta_ads_0009"
down_revision = "meta_ads_0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE ad_objects ADD COLUMN reach bigint, ADD COLUMN clicks bigint")
