"""Day 07: local simulated refund lifecycle; never calls a payment gateway."""
from app.core.security import SecurityContext
from app.db.database import connect, dumps
from app.services.rules import valid_amount
from app.services.tasking import new_id

TRANSITIONS = {
    "accepted": {"processing"},
    "processing": {"succeeded", "failed"},
}


class RefundStatusConflict(Exception):
    """Refund or corresponding order state does not permit a transition."""


def _visible_refund(conn, ctx, refund_id):
    if ctx.role not in {"customer", "agent", "admin"}:
        raise PermissionError("REFUND_ROLE_NOT_ALLOWED")
    row = conn.execute(
        "SELECT * FROM refund_requests WHERE id=? AND tenant_id=?",
        (refund_id, ctx.tenant_id),
    ).fetchone()
    if row is None:
        raise LookupError("REFUND_NOT_FOUND")
    if ctx.role == "customer" and row["user_id"] != ctx.user_id:
        raise PermissionError("REFUND_ACCESS_DENIED")
    return dict(row)


def get_refund(ctx: SecurityContext, refund_id: str):
    with connect() as conn:
        return _visible_refund(conn, ctx, refund_id)


def change_refund_status(ctx: SecurityContext, refund_id: str, expected_status: str,
                         target_status: str, comment: str = "") -> tuple[dict, bool]:
    """Serialize CAS, refund update, order update and audit in one transaction.

    Accepted refers to the existing local submission, not a completed payment.
    Replaying the exact legal transition after success makes no extra writes.
    """
    if ctx.role not in {"agent", "admin"}:
        raise PermissionError("REFUND_STATUS_ROLE_REQUIRED")
    if target_status not in TRANSITIONS.get(expected_status, set()):
        raise RefundStatusConflict("INVALID_REFUND_TRANSITION")
    if target_status == "failed" and not comment.strip():
        raise RefundStatusConflict("FAILURE_REASON_REQUIRED")

    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        refund = _visible_refund(conn, ctx, refund_id)
        if refund["status"] == target_status:
            return refund, False
        if refund["status"] != expected_status:
            raise RefundStatusConflict("REFUND_STATUS_CONFLICT")

        order = conn.execute(
            "SELECT * FROM orders WHERE id=? AND tenant_id=? AND user_id=?",
            (refund["order_id"], ctx.tenant_id, refund["user_id"]),
        ).fetchone()
        if order is None:
            raise RefundStatusConflict("REFUND_ORDER_NOT_FOUND")
        # Trust a legacy accepted row only if it still matches the original
        # paid/unshipped order; never silently mark unrelated orders refunded.
        allowed_order_status = {"paid", "refund_processing"} if expected_status == "accepted" else {"refund_processing"}
        if (order["status"] not in allowed_order_status
                or order["payment_status"] != "paid"
                or order["shipment_status"] != "not_shipped"
                or not valid_amount(refund["amount"])
                or order["amount"] != refund["amount"]):
            raise RefundStatusConflict("REFUND_ORDER_STATE_CONFLICT")
        # No ambiguous legacy multiple-refund rows may change the same order.
        count = conn.execute(
            "SELECT COUNT(*) FROM refund_requests WHERE tenant_id=? AND order_id=?",
            (ctx.tenant_id, refund["order_id"]),
        ).fetchone()[0]
        if count != 1:
            raise RefundStatusConflict("AMBIGUOUS_REFUND_HISTORY")

        next_order_status = {"processing": "refund_processing", "succeeded": "refunded", "failed": "refund_failed"}[target_status]
        next_payment_status = "refunded" if target_status == "succeeded" else "paid"
        changed = conn.execute(
            "UPDATE refund_requests SET status=? WHERE id=? AND tenant_id=? AND status=?",
            (target_status, refund_id, ctx.tenant_id, expected_status),
        )
        if changed.rowcount != 1:
            raise RefundStatusConflict("REFUND_STATUS_CONFLICT")
        conn.execute(
            "UPDATE orders SET status=?, payment_status=? WHERE id=? AND tenant_id=? AND user_id=?",
            (next_order_status, next_payment_status, refund["order_id"], ctx.tenant_id, refund["user_id"]),
        )
        conn.execute(
            "INSERT INTO audit_logs(trace_id,actor_id,action,detail_json) VALUES(?,?,?,?)",
            (new_id("trace"), ctx.user_id, "refund_status_changed",
             dumps({"refund_id": refund_id, "order_id": refund["order_id"], "tenant_id": ctx.tenant_id,
                    "from_status": expected_status, "to_status": target_status,
                    "order_status": next_order_status, "payment_status": next_payment_status,
                    "actor_role": ctx.role, "comment": comment.strip()})),
        )
        refund["status"] = target_status
        return refund, True
