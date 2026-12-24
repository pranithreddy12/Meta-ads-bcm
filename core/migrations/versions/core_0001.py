"""Roles, tenants, product installs, event tables. Forward only."""

from alembic import op

from core.rls import enable_rls

revision = "core_0001"
down_revision = None
branch_labels = ("core",)
depends_on = None

NEW_ID = "id uuid PRIMARY KEY DEFAULT gen_random_uuid()"
CREATED = "created_at timestamptz NOT NULL DEFAULT now()"
TENANT = "tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE"


def upgrade() -> None:
    for role in ("platform_app", "platform_relay"):
        op.execute(
            f"DO $$ BEGIN IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = '{role}') "
            f"THEN CREATE ROLE {role} NOLOGIN NOSUPERUSER NOBYPASSRLS; END IF; END $$"
        )
        op.execute(f"GRANT USAGE ON SCHEMA public TO {role}")

    op.execute(
        f"CREATE TABLE tenants ({NEW_ID}, {CREATED}, name text NOT NULL, "
        "legal_name text, timezone text NOT NULL, currency char(3) NOT NULL, "
        "status text NOT NULL DEFAULT 'active')"
    )
    enable_rls("tenants", "SELECT", column="id")

    op.execute(
        f"CREATE TABLE product_installs ({NEW_ID}, {CREATED}, {TENANT}, "
        "product_key text NOT NULL, version int NOT NULL, "
        "status text NOT NULL DEFAULT 'installed', mode text NOT NULL DEFAULT 'shadow' "
        "CHECK (mode IN ('shadow', 'supervised', 'autopilot')), "
        "settings jsonb NOT NULL DEFAULT '{}', UNIQUE (tenant_id, product_key))"
    )
    enable_rls("product_installs", "SELECT, INSERT, UPDATE")

    op.execute(
        f"CREATE TABLE outbox ({NEW_ID}, {CREATED}, {TENANT}, type text NOT NULL, "
        "payload jsonb NOT NULL, dedupe_key text NOT NULL, published_at timestamptz, "
        "UNIQUE (tenant_id, dedupe_key))"
    )
    op.execute("CREATE INDEX outbox_pending ON outbox (created_at) WHERE published_at IS NULL")
    enable_rls("outbox", "SELECT, INSERT")

    op.execute(
        f"CREATE TABLE event_deliveries ({NEW_ID}, {CREATED}, {TENANT}, "
        "event_id uuid NOT NULL REFERENCES outbox(id) ON DELETE CASCADE, consumer text NOT NULL, "
        "status text NOT NULL DEFAULT 'pending', attempts int NOT NULL DEFAULT 0, "
        "UNIQUE (event_id, consumer))"
    )
    enable_rls("event_deliveries", "SELECT, INSERT, UPDATE")

    op.execute(
        f"CREATE TABLE dead_letters ({NEW_ID}, {CREATED}, {TENANT}, "
        "event_id uuid NOT NULL REFERENCES outbox(id) ON DELETE CASCADE, "
        "consumer text NOT NULL, error text NOT NULL)"
    )
    enable_rls("dead_letters", "SELECT, INSERT")

    # The relay finds pending events across tenants and nothing else.
    op.execute("GRANT SELECT, UPDATE (published_at) ON outbox TO platform_relay")
    op.execute("CREATE POLICY relay ON outbox TO platform_relay USING (true) WITH CHECK (true)")
