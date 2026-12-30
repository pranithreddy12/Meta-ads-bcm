"""What people did with a Page post. Forward only."""

from alembic import op

revision = "meta_ads_0021"
down_revision = "meta_ads_0020"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE posts ADD COLUMN reactions int, ADD COLUMN comments int")
    op.execute("GRANT UPDATE (reactions, comments) ON posts TO platform_app")
