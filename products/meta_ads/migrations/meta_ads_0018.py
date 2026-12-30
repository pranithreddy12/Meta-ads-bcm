"""Posts for the client's Page, written from the chosen plan or typed by them. Forward only."""

from alembic import op

from core.rls import enable_rls, tenant_key

revision = "meta_ads_0018"
down_revision = "meta_ads_0017"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE strategies ADD COLUMN posts_status text "
        "CHECK (posts_status IN ('wanted', 'working', 'done', 'failed')), "
        "ADD COLUMN posts_error text, ADD COLUMN posts_started_at timestamptz"
    )
    op.execute(
        "GRANT UPDATE (posts_status, posts_error, posts_started_at) ON strategies TO platform_app"
    )
    op.execute(
        "CREATE TABLE posts (id uuid PRIMARY KEY DEFAULT gen_random_uuid(), "
        "created_at timestamptz NOT NULL DEFAULT now(), "
        "tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE, "
        "strategy_id uuid REFERENCES strategies(id), "
        "source text NOT NULL CHECK (source IN ('ai', 'user')), "
        "body text NOT NULL, "
        "publish_at timestamptz NOT NULL, "
        "status text NOT NULL DEFAULT 'draft' CHECK (status IN "
        "('draft', 'scheduled', 'publishing', 'published', 'failed', 'unknown', 'cancelled')), "
        "claimed_at timestamptz, "
        "external_id text, published_at timestamptz, error text)"
    )
    tenant_key("posts", "strategy_id", "strategies")
    enable_rls(
        "posts",
        "SELECT, INSERT, UPDATE (body, publish_at, status, claimed_at, external_id, published_at, "
        "error)",
    )
