"""Staff logins: a name on each membership, removal, and single-use invite links. Forward only."""

from alembic import op

from core.rls import enable_rls

revision = "core_0015"
down_revision = "core_0014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE memberships ADD COLUMN name text")
    op.execute("GRANT DELETE ON memberships TO platform_app")
    # Only a hash of the link's secret is kept.
    op.execute(
        "CREATE TABLE invites (id uuid PRIMARY KEY DEFAULT gen_random_uuid(), "
        "created_at timestamptz NOT NULL DEFAULT now(), "
        "tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE, "
        "name text NOT NULL, token_hash text NOT NULL, expires_at timestamptz NOT NULL, "
        "UNIQUE (tenant_id, token_hash))"
    )
    enable_rls("invites", "SELECT, INSERT, DELETE")
