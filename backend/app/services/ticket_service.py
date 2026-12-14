"""Customer self-service ticket creation use case."""

from app.core.security import SecurityContext
from app.services.tools import create_ticket_with_result, get_order


def create_customer_ticket(ctx: SecurityContext, order_id: str | None, category: str, description: str):
    """Create a ticket for the current demo customer.

    If an order is supplied, tenant and order ownership are checked before
    any ticket is written.
    """
    if ctx.role != "customer":
        raise PermissionError("CUSTOMER_ROLE_REQUIRED")

    if order_id is not None:
        get_order(order_id, ctx)

    return create_ticket_with_result(
        ctx=ctx,
        order_id=order_id,
        category=category,
        description=description,
        complaint=(category == "complaint"),
        source="customer",
    )
