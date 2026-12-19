"""Day 04: transactional ticket lifecycle and audit logging."""
from app.core.security import SecurityContext
from app.db.database import connect, dumps
from app.services.tasking import new_id

NEXT_STATUS = {
    "open": "in_progress",
    "in_progress": "resolved",
    "resolved": "closed",
}


class TicketStatusConflict(Exception):
    """The requested transition cannot be applied to the current state."""


def change_ticket_status(
    ctx: SecurityContext, ticket_id: str, expected_status: str, target_status: str
) -> tuple[dict, bool]:
    """Return the updated ticket and whether a change was made.

    SQLite's write transaction serializes concurrent changes. The comparison,
    update and audit insert all run on the same connection and commit together.
    """
    if ctx.role not in {"agent", "admin"}:
        raise PermissionError("TICKET_STATUS_ROLE_REQUIRED")

    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT * FROM tickets WHERE id=? AND tenant_id=?",
            (ticket_id, ctx.tenant_id),
        ).fetchone()
        if row is None:
            raise LookupError("TICKET_NOT_FOUND")

        current = row["status"]
        if NEXT_STATUS.get(expected_status) != target_status:
            raise TicketStatusConflict("INVALID_TICKET_TRANSITION")
        # Same legal transition retried after success: no second audit entry.
        if current == target_status:
            return dict(row), False
        if current != expected_status:
            raise TicketStatusConflict("TICKET_STATUS_CONFLICT")

        result = conn.execute(
            "UPDATE tickets SET status=? WHERE id=? AND tenant_id=? AND status=?",
            (target_status, ticket_id, ctx.tenant_id, expected_status),
        )
        if result.rowcount != 1:
            raise TicketStatusConflict("TICKET_STATUS_CONFLICT")
        conn.execute(
            "INSERT INTO audit_logs(trace_id,actor_id,action,detail_json) VALUES(?,?,?,?)",
            (
                new_id("trace"),
                ctx.user_id,
                "ticket_status_changed",
                dumps({
                    "ticket_id": ticket_id,
                    "tenant_id": ctx.tenant_id,
                    "from_status": current,
                    "to_status": target_status,
                    "actor_role": ctx.role,
                }),
            ),
        )
        updated = conn.execute(
            "SELECT * FROM tickets WHERE id=? AND tenant_id=?",
            (ticket_id, ctx.tenant_id),
        ).fetchone()
        return dict(updated), True
