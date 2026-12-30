"""Who let a post out, so one Claude approved is checked again before it is sent. Forward only."""

from alembic import op

revision = "meta_ads_0024"
down_revision = "meta_ads_0023"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE posts ADD COLUMN approved_by text")
    op.execute("GRANT UPDATE (approved_by) ON posts TO platform_app")
    op.execute("GRANT UPDATE (approved_by, real) ON launches TO platform_app")
