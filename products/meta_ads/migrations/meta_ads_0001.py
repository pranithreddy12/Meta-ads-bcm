"""Ad data and optimiser decisions. Forward only."""

from alembic import op

from core.rls import enable_rls

revision = "meta_ads_0001"
down_revision = None
branch_labels = ("meta_ads",)
depends_on = "core_0004"

NEW_ID = "id uuid PRIMARY KEY DEFAULT gen_random_uuid()"
CREATED = "created_at timestamptz NOT NULL DEFAULT now()"
TENANT = "tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE"


def table(name: str, grants: str, body: str) -> None:
    op.execute(f"CREATE TABLE {name} ({NEW_ID}, {CREATED}, {TENANT}, {body})")
    enable_rls(name, grants)


def upgrade() -> None:
    table(
        "ad_accounts",
        "SELECT, INSERT, UPDATE",
        "external_id text NOT NULL, status int NOT NULL, timezone text NOT NULL, "
        "currency char(3) NOT NULL, last_synced_at timestamptz NOT NULL, "
        "UNIQUE (tenant_id, external_id)",
    )
    table(
        "ad_objects",
        "SELECT, INSERT, UPDATE",
        "account_id text NOT NULL, kind text NOT NULL, meta_id text NOT NULL, name text NOT NULL, "
        "campaign_id text, status text NOT NULL, effective_status text NOT NULL, "
        "daily_budget bigint, budget_changed_at timestamptz, UNIQUE (tenant_id, meta_id)",
    )
    table(
        "insights_daily",
        "SELECT, INSERT, UPDATE",
        "account_id text NOT NULL, ad_id text NOT NULL, campaign_id text NOT NULL, "
        "date date NOT NULL, spend bigint NOT NULL, impressions bigint NOT NULL, "
        "frequency numeric NOT NULL, actions jsonb NOT NULL, UNIQUE (tenant_id, ad_id, date)",
    )
    table(
        "decisions",
        "SELECT, INSERT",
        "rule text NOT NULL, target text NOT NULL, day date NOT NULL, inputs jsonb NOT NULL, "
        "before jsonb, after jsonb, reason text NOT NULL, verdict jsonb, mandate_version int, "
        "mode text, UNIQUE (tenant_id, target, rule, day)",
    )
