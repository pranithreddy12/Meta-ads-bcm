"""Lifetime budgets, account-level spend, and whether the last read failed. Forward only."""

from alembic import op

from core.rls import enable_rls

revision = "meta_ads_0005"
down_revision = "meta_ads_0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE ad_objects ADD COLUMN lifetime_budget bigint")
    op.execute("ALTER TABLE ad_accounts ADD COLUMN read_failed boolean NOT NULL DEFAULT false")
    op.execute(
        "CREATE TABLE account_spend (id uuid PRIMARY KEY DEFAULT gen_random_uuid(), "
        "created_at timestamptz NOT NULL DEFAULT now(), "
        "tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE, "
        "account_id text NOT NULL, date date NOT NULL, spend bigint NOT NULL, "
        "UNIQUE (tenant_id, account_id, date))"
    )
    enable_rls("account_spend", "SELECT, INSERT, UPDATE")
