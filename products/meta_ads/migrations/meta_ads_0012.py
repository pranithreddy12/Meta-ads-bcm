"""What the diagnosis needs from Meta: whole-account clicks and leads by day, a year back, and
how many people each ad reached in seven days. Forward only."""

from alembic import op

revision = "meta_ads_0012"
down_revision = "meta_ads_0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Null on days read before this migration, until the next long read fills them.
    op.execute(
        "ALTER TABLE account_spend ADD COLUMN impressions bigint, ADD COLUMN clicks bigint, "
        "ADD COLUMN leads bigint"
    )
    op.execute("ALTER TABLE ad_accounts ADD COLUMN history_read boolean NOT NULL DEFAULT false")
    op.execute("ALTER TABLE insights_daily ADD COLUMN reach7 bigint")
