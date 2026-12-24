"""Gaps found in the audit: billing after a cancellation, and listing a person's
businesses. Forward only."""

from alembic import op

revision = "core_0010"
down_revision = "core_0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE subscriptions ADD COLUMN months_before int NOT NULL DEFAULT 0")
    # "Which businesses are mine" spans tenants, which the app role cannot.
    op.execute("GRANT SELECT (tenant_id, clerk_user_id) ON memberships TO platform_console")
    op.execute("CREATE POLICY console ON memberships FOR SELECT TO platform_console USING (true)")
    # A client who reconnects lets go of the old Page and ad account.
    op.execute("GRANT DELETE ON webhook_routes TO platform_console")
    # The operator's product switches.
    op.execute("GRANT SELECT (product_key, status) ON product_installs TO platform_console")
    op.execute("GRANT UPDATE (status) ON product_installs TO platform_console")
