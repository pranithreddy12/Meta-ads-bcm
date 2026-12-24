"""Memberships, connections, brain, mandates, kill switches, audit. Forward only."""

from alembic import op

from core.rls import CURRENT_TENANT, enable_rls

revision = "core_0002"
down_revision = "core_0001"
branch_labels = None
depends_on = None

NEW_ID = "id uuid PRIMARY KEY DEFAULT gen_random_uuid()"
CREATED = "created_at timestamptz NOT NULL DEFAULT now()"
TENANT = "tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE"


def table(name: str, grants: str, body: str) -> None:
    op.execute(f"CREATE TABLE {name} ({NEW_ID}, {CREATED}, {TENANT}, {body})")
    enable_rls(name, grants)


def upgrade() -> None:
    # A signed-up user creates their own tenant; its owner may delete it.
    op.execute("GRANT INSERT, DELETE ON tenants TO platform_app")

    table(
        "memberships",
        "SELECT, INSERT",
        "clerk_user_id text NOT NULL, role text NOT NULL CHECK (role IN ('owner', 'member')), "
        "UNIQUE (tenant_id, clerk_user_id)",
    )
    table(
        "connections",
        "SELECT, INSERT, UPDATE, DELETE",
        "provider text NOT NULL, external_ids jsonb NOT NULL DEFAULT '{}', "
        "ciphertext bytea NOT NULL, wrapped_key bytea NOT NULL, key_id text NOT NULL, "
        "status text NOT NULL DEFAULT 'active', expires_at timestamptz, "
        "UNIQUE (tenant_id, provider)",
    )
    table(
        "brain_facts",
        "SELECT, INSERT, UPDATE, DELETE",
        "key text NOT NULL, value jsonb NOT NULL, source text NOT NULL, confirmed_by text, "
        "confirmed_at timestamptz, UNIQUE (tenant_id, key)",
    )
    # Claim text and proof cannot be edited: revoke and add a new one.
    table(
        "claims",
        "SELECT, INSERT, UPDATE (approved_by, approved_at, revoked_at)",
        "text text NOT NULL, proof text NOT NULL, approved_by text, approved_at timestamptz, "
        "revoked_at timestamptz",
    )
    table(
        "brand_assets",
        "SELECT, INSERT, DELETE",
        "kind text NOT NULL, storage_key text NOT NULL, sha256 text NOT NULL",
    )
    table(
        "mandates",
        "SELECT, INSERT",
        "version int NOT NULL, daily_cap bigint NOT NULL, weekly_cap bigint NOT NULL, "
        "monthly_cap bigint NOT NULL, max_step_pct int NOT NULL, cooldown_hours int NOT NULL, "
        "offers jsonb NOT NULL, locations jsonb NOT NULL, "
        "mode text NOT NULL CHECK (mode IN ('shadow', 'supervised', 'autopilot')), "
        "watchdog_may_pause boolean NOT NULL, starts_at timestamptz NOT NULL, "
        "ends_at timestamptz NOT NULL, signer text NOT NULL, signer_name text NOT NULL, "
        "signed_at timestamptz NOT NULL DEFAULT now(), content_hash text NOT NULL, "
        "UNIQUE (tenant_id, version), "
        "CHECK (daily_cap > 0 AND daily_cap <= weekly_cap AND weekly_cap <= monthly_cap), "
        "CHECK (starts_at < ends_at)",
    )
    table(
        "audit_log",
        "SELECT, INSERT",
        "actor text NOT NULL, action text NOT NULL, target text NOT NULL, before jsonb, "
        "after jsonb, mandate_version int",
    )

    # Kill switches: tenant_id NULL means platform-wide, set only by the operator.
    op.execute(
        f"CREATE TABLE kill_switches ({NEW_ID}, {CREATED}, "
        "tenant_id uuid REFERENCES tenants(id) ON DELETE CASCADE, "
        "scope text NOT NULL CHECK (scope IN ('global', 'tenant', 'product', 'account')), "
        "target text NOT NULL DEFAULT '', active boolean NOT NULL DEFAULT true, "
        "by_operator boolean NOT NULL DEFAULT false, reason text NOT NULL, "
        "set_by text NOT NULL, CHECK ((scope = 'global') = (tenant_id IS NULL)))"
    )
    op.execute("ALTER TABLE kill_switches ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE kill_switches FORCE ROW LEVEL SECURITY")
    own = f"tenant_id = {CURRENT_TENANT}"
    op.execute(
        f"CREATE POLICY see ON kill_switches FOR SELECT USING ({own} OR tenant_id IS NULL)"
    )
    op.execute(
        f"CREATE POLICY add ON kill_switches FOR INSERT WITH CHECK ({own} AND NOT by_operator)"
    )
    op.execute(
        f"CREATE POLICY release ON kill_switches FOR UPDATE USING ({own} AND NOT by_operator) "
        f"WITH CHECK ({own} AND NOT by_operator)"
    )
    op.execute("GRANT SELECT, INSERT, UPDATE (active) ON kill_switches TO platform_app")

    # Global, non-personal: what remains after an account is deleted, and niche packs.
    op.execute(
        f"CREATE TABLE deletion_log ({NEW_ID}, {CREATED}, deleted_tenant uuid NOT NULL)"
    )
    op.execute("GRANT INSERT ON deletion_log TO platform_app")
    op.execute(
        f"CREATE TABLE niche_pack_versions ({NEW_ID}, {CREATED}, key text NOT NULL, "
        "version int NOT NULL, data jsonb NOT NULL, UNIQUE (key, version))"
    )
    op.execute("GRANT SELECT ON niche_pack_versions TO platform_app")
