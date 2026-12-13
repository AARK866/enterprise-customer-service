"""Order lookup use case shared by REST API and conversational entrypoints."""

from app.core.security import SecurityContext
from app.services.tools import get_order


def query_order(order_id: str, ctx: SecurityContext) -> dict:
    """Return an order only after tenant and owner authorization checks."""
    normalized_order_id = (order_id or "").strip().upper()
    if not normalized_order_id:
        raise ValueError("ORDER_ID_REQUIRED")
    return get_order(normalized_order_id, ctx)
