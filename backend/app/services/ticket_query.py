"""Ticket list/detail use cases with tenant and owner-level access control."""

from app.core.security import SecurityContext
from app.db.database import fetch_all, fetch_one

_ALLOWED_ROLES = {"customer", "agent", "admin"}


def _validate_role(ctx: SecurityContext) -> None:
    if ctx.role not in _ALLOWED_ROLES:
        raise PermissionError("TICKET_ROLE_NOT_ALLOWED")


def list_tickets(
    ctx: SecurityContext,
    *,
    status: str | None = None,
    priority: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> list[dict]:
    """List tickets visible to the current identity.

    Customers can only see their own tickets. Agents and admins can see all
    tickets in their tenant. Tenant filtering is always applied.
    """
    _validate_role(ctx)
    conditions = ["tenant_id = ?"]
    params: list[object] = [ctx.tenant_id]

    if ctx.role == "customer":
        conditions.append("user_id = ?")
        params.append(ctx.user_id)
    if status:
        conditions.append("status = ?")
        params.append(status)
    if priority:
        conditions.append("priority = ?")
        params.append(priority)

    params.extend([limit, offset])
    sql = (
        "SELECT * FROM tickets WHERE "
        + " AND ".join(conditions)
        + " ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?"
    )
    return fetch_all(sql, tuple(params))


def get_ticket(ctx: SecurityContext, ticket_id: str) -> dict | None:
    """Return one ticket if it belongs to the current tenant and is visible."""
    _validate_role(ctx)
    ticket = fetch_one(
        "SELECT * FROM tickets WHERE id = ? AND tenant_id = ?",
        (ticket_id, ctx.tenant_id),
    )
    if ticket is None:
        return None
    if ctx.role == "customer" and ticket["user_id"] != ctx.user_id:
        raise PermissionError("TICKET_ACCESS_DENIED")
    return ticket
