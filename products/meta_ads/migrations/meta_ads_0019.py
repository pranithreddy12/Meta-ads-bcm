"""Reels: a client's clip sent to Reel Studio, and what came back for them to approve. Forward
only."""

from alembic import op

from core.rls import enable_rls

revision = "meta_ads_0019"
down_revision = "meta_ads_0018"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "CREATE TABLE reels (id uuid PRIMARY KEY DEFAULT gen_random_uuid(), "
        "created_at timestamptz NOT NULL DEFAULT now(), "
        "tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE, "
        "clip_id uuid NOT NULL, "  # not a key: the clip may be deleted, the reel stays
        "form jsonb NOT NULL, photo_ids jsonb NOT NULL, "
        "status text NOT NULL DEFAULT 'wanted' CHECK (status IN "
        "('wanted', 'rendering', 'ready', 'approved', 'blocked', 'failed', 'discarded')), "
        "job_id text, video_key text, words jsonb, reasons jsonb NOT NULL DEFAULT '[]', "
        "approved_by text, approved_at timestamptz)"
    )
    enable_rls(
        "reels",
        "SELECT, INSERT, UPDATE (status, job_id, video_key, words, reasons, approved_by, "
        "approved_at)",
    )
