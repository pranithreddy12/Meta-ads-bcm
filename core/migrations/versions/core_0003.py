"""CRM and lead capture. Forward only."""

from alembic import op

from core.rls import enable_rls

revision = "core_0003"
down_revision = "core_0002"
branch_labels = None
depends_on = None

NEW_ID = "id uuid PRIMARY KEY DEFAULT gen_random_uuid()"
CREATED = "created_at timestamptz NOT NULL DEFAULT now()"
TENANT = "tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE"
LEAD = "lead_id uuid NOT NULL REFERENCES leads(id) ON DELETE CASCADE"
CONTACT = "contact_id uuid NOT NULL REFERENCES contacts(id) ON DELETE CASCADE"


def table(name: str, grants: str, body: str) -> None:
    op.execute(f"CREATE TABLE {name} ({NEW_ID}, {CREATED}, {TENANT}, {body})")
    enable_rls(name, grants)


def upgrade() -> None:
    op.execute("GRANT UPDATE (legal_name) ON tenants TO platform_app")
    op.execute(
        "CREATE POLICY own_update ON tenants FOR UPDATE "
        "USING (id = nullif(current_setting('app.tenant_id', true), '')::uuid)"
    )
    # The scheduler needs to know which tenants run which product, and nothing else.
    op.execute(
        "GRANT SELECT (tenant_id, product_key, status) ON product_installs TO platform_relay"
    )
    op.execute("CREATE POLICY relay ON product_installs FOR SELECT TO platform_relay USING (true)")

    table(
        "contacts",
        "SELECT, INSERT, UPDATE",
        "name text, email text, phone text, UNIQUE (tenant_id, email)",
    )
    table(
        "leads",
        "SELECT, INSERT, UPDATE (score)",
        f"{CONTACT}, source text NOT NULL, external_lead_id text NOT NULL, "
        "answers jsonb NOT NULL, score int, UNIQUE (tenant_id, external_lead_id)",
    )
    table("lead_stages", "SELECT, INSERT", f"{LEAD}, stage text NOT NULL, set_by text NOT NULL")
    table(
        "conversations",
        "SELECT, INSERT, UPDATE (channel)",
        f"{LEAD}, channel text NOT NULL, UNIQUE (lead_id, channel)",
    )
    table(
        "messages",
        "SELECT, INSERT, UPDATE (status, sent_at)",
        "conversation_id uuid NOT NULL REFERENCES conversations(id) ON DELETE CASCADE, "
        "direction text NOT NULL, subject text NOT NULL, body text NOT NULL, "
        "idempotency_key text NOT NULL, status text NOT NULL, sent_at timestamptz, "
        "UNIQUE (tenant_id, idempotency_key)",
    )
    table(
        "consents",
        "SELECT, INSERT",
        f"{CONTACT}, channel text NOT NULL, text_shown text NOT NULL, source text NOT NULL, "
        "UNIQUE (contact_id, channel, source)",
    )
    table(
        "suppressions",
        "SELECT, INSERT",
        "channel text NOT NULL, address_hash text NOT NULL, reason text NOT NULL, "
        "UNIQUE (tenant_id, channel, address_hash)",
    )

    # Global: a webhook arrives before we know the tenant. Payloads hold ids, not personal data.
    op.execute(
        f"CREATE TABLE webhook_events ({NEW_ID}, {CREATED}, provider text NOT NULL, "
        "event_key text NOT NULL, payload jsonb NOT NULL, attempts int NOT NULL DEFAULT 0, "
        "next_attempt_at timestamptz NOT NULL DEFAULT now(), processed_at timestamptz, "
        "outcome text, UNIQUE (provider, event_key))"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE (attempts, next_attempt_at, processed_at, outcome) "
        "ON webhook_events TO platform_app"
    )
    # Only the operator writes routes, so no client can claim another's Page.
    op.execute(
        f"CREATE TABLE webhook_routes ({NEW_ID}, {CREATED}, {TENANT}, provider text NOT NULL, "
        "external_id text NOT NULL, UNIQUE (provider, external_id))"
    )
    op.execute("GRANT SELECT ON webhook_routes TO platform_app")
