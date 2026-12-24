"""Meta's data deletion requests. Not a tenant's table: Meta names a Facebook user, not a
client of ours. Forward only."""

from alembic import op

revision = "core_0009"
down_revision = "core_0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "CREATE TABLE deletion_requests (code text PRIMARY KEY, meta_user_id text NOT NULL, "
        "created_at timestamptz NOT NULL DEFAULT now(), completed_at timestamptz)"
    )
    # The public status page learns only whether a code is done, never whose it is.
    op.execute("GRANT INSERT, SELECT (code, completed_at) ON deletion_requests TO platform_app")
    op.execute("GRANT SELECT, UPDATE (completed_at) ON deletion_requests TO platform_console")
