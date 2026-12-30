"""Publishing video: a post may carry an approved reel, and a reel may be an ad. Forward only."""

from alembic import op

from core.rls import tenant_key

revision = "meta_ads_0020"
down_revision = "meta_ads_0019"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE posts ADD COLUMN reel_id uuid REFERENCES reels(id)")
    tenant_key("posts", "reel_id", "reels")
    op.execute("ALTER TABLE creatives ADD COLUMN video_key text")
