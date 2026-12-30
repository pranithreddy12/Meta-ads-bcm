"""Web searches are counted and capped like AI spend. Forward only."""

from alembic import op

revision = "core_0012"
down_revision = "core_0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE llm_usage ADD COLUMN searches int NOT NULL DEFAULT 0")
    op.execute("GRANT UPDATE (searches) ON llm_usage TO platform_app")
    op.execute("GRANT SELECT (searches) ON llm_usage TO platform_console")
