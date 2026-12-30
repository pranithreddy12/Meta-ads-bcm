"""The client's photos and clips are kept beside the logo. Forward only."""

from alembic import op

revision = "core_0013"
down_revision = "core_0012"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE brand_assets ADD COLUMN name text, ADD COLUMN content_type text, "
        "ADD COLUMN bytes bigint, ADD COLUMN uploaded_by text"  # who confirmed the rights
    )
    op.execute(
        "CREATE UNIQUE INDEX brand_assets_media ON brand_assets (tenant_id, storage_key) "
        "WHERE kind IN ('photo', 'clip')"
    )
