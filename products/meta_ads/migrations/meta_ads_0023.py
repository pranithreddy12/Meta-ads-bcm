"""Whether a launch went to a real ad account or to the pretend one. Forward only."""

from alembic import op

revision = "meta_ads_0023"
down_revision = "meta_ads_0022"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE launches ADD COLUMN real boolean NOT NULL DEFAULT false")
