"""Keys between tenant tables include the tenant. Forward only."""

from core.rls import tenant_key

revision = "core_0006"
down_revision = "core_0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for table, column, parent in (
        ("consents", "contact_id", "contacts"),
        ("conversations", "lead_id", "leads"),
        ("dead_letters", "event_id", "outbox"),
        ("event_deliveries", "event_id", "outbox"),
        ("leads", "contact_id", "contacts"),
        ("lead_stages", "lead_id", "leads"),
        ("messages", "conversation_id", "conversations"),
    ):
        tenant_key(table, column, parent)
