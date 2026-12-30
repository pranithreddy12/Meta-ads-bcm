"""What was found out about the market, and requests to go and look. Forward only."""

from alembic import op

from core.rls import enable_rls

revision = "meta_ads_0013"
down_revision = "meta_ads_0012"
branch_labels = None
depends_on = None

HEAD = (
    "id uuid PRIMARY KEY DEFAULT gen_random_uuid(), created_at timestamptz NOT NULL DEFAULT "
    "now(), tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE"
)


def upgrade() -> None:
    op.execute(
        f"CREATE TABLE research_runs ({HEAD}, status text NOT NULL DEFAULT 'requested' "
        "CHECK (status IN ('requested', 'working', 'ready', 'failed')), "
        "kept int NOT NULL DEFAULT 0, dropped int NOT NULL DEFAULT 0, error text)"
    )
    enable_rls("research_runs", "SELECT, INSERT, UPDATE (status, kept, dropped, error)")
    op.execute(
        f"CREATE TABLE findings ({HEAD}, "
        "topic text NOT NULL CHECK (topic IN ('competitor', 'complaint', 'demand')), "
        "competitor text, statement text NOT NULL, "
        "kind text NOT NULL CHECK (kind IN ('fact', 'inference')), "
        # A web address, or for something a person saw, where they saw it in their own words.
        "source text NOT NULL, "
        # How old the search says the page is, as it says it.
        "source_dated text, "
        # Only words that were found on the page.
        "quote text, "
        "seen_on date NOT NULL, expires_on date NOT NULL, "
        "entered_by text NOT NULL)"  # 'ai', or the person
    )
    # Never deleted, only expired: a plan made from a finding can still show it.
    enable_rls("findings", "SELECT, INSERT, UPDATE (expires_on)")
