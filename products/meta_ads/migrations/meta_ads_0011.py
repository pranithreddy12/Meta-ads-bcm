"""Remember which lead stages Meta refused, so they are tried after the others. Forward only."""

from alembic import op

revision = "meta_ads_0011"
down_revision = "meta_ads_0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE crm_events ADD COLUMN refused int NOT NULL DEFAULT 0")
