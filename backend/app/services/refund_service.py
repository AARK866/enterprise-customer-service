"""Read-only assessment and guarded mock refund submission."""
from app.core.security import SecurityContext
from app.db.database import connect, dumps
from app.services.rules import (
    approval_chain, refund_decision, refund_eligibility, refund_risk, valid_amount,
)
from app.services.tasking import new_id

POLICY_VERSION = "day06-v1"


def _assessment(conn, order_id, ctx):
    if ctx.role not in {"customer", "agent", "admin"}:
        raise PermissionError("REFUND_ROLE_NOT_ALLOWED")
    order = conn.execute("SELECT * FROM orders WHERE id=? AND tenant_id=?",
                         (order_id, ctx.tenant_id)).fetchone()
    if order is None:
        raise ValueError("ORDER_NOT_FOUND")
    if ctx.role == "customer" and order["user_id"] != ctx.user_id:
        raise PermissionError("ORDER_ACCESS_DENIED")
    customer = conn.execute("SELECT * FROM customers WHERE id=? AND tenant_id=?",
                            (order["user_id"], ctx.tenant_id)).fetchone()
    if customer is None:
        raise PermissionError("CUSTOMER_NOT_FOUND")
    history = conn.execute("SELECT id FROM refund_requests WHERE order_id=? AND tenant_id=?",
                           (order_id, ctx.tenant_id)).fetchall()
    order, customer = dict(order), dict(customer)
    eligibility = refund_eligibility(order, history)
    risk = refund_risk(order, customer, eligibility)
    decision = refund_decision(eligibility, risk)
    return {
        "order_id": order["id"], "amount": order["amount"] if valid_amount(order["amount"]) else None,
        "policy_version": POLICY_VERSION,
        "eligibility": eligibility, "risk": risk, "decision": decision,
        "approval_chain": approval_chain(risk) if decision == "human_approval" else [],
    }


def assess_refund(order_id: str, ctx: SecurityContext) -> dict:
    """Read-only, consistent DB snapshot; no task, ticket or refund created."""
    with connect() as conn:
        conn.execute("BEGIN")
        return _assessment(conn, order_id, ctx)


def submit_checked_refund(ctx, order_id, reason, *, approved_assessment=None, approved_roles=()):
    """Recheck under a write transaction; only mock insertion, never a payment API.

    Return assessment and optional refund. A stale approval/changed order never
    silently authorizes execution. A duplicate is blocked, not submitted again.
    """
    if ctx.role != "customer":
        raise PermissionError("CUSTOMER_ROLE_REQUIRED")
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        current = _assessment(conn, order_id, ctx)
        if approved_assessment is None:
            allowed = current["decision"] == "auto_refund"
        else:
            allowed = (
                current["eligibility"]["eligible"]
                and approved_assessment.get("policy_version") == POLICY_VERSION
                and approved_assessment.get("order_id") == order_id
                and approved_assessment.get("amount") == current["amount"]
                and approved_assessment.get("decision") == "human_approval"
                and tuple(approved_assessment.get("approval_chain", [])) == tuple(approved_roles)
                and set(current["approval_chain"]).issubset(approved_roles)
                and current["risk"]["score"] <= approved_assessment.get("risk", {}).get("score", -1)
                and set(current["risk"]["reasons"]).issubset(approved_assessment.get("risk", {}).get("reasons", []))
            )
        if not allowed:
            return current, None

        rid = new_id("refund")
        key = f"refund:{ctx.tenant_id}:{order_id}"
        conn.execute(
            """INSERT INTO refund_requests(id,tenant_id,user_id,order_id,idempotency_key,amount,status,external_refund_id,reason)
               VALUES(?,?,?,?,?,?,?,?,?)""",
            (rid, ctx.tenant_id, ctx.user_id, order_id, key, current["amount"],
             "accepted", "RF-" + rid[-8:].upper(), reason),
        )
        conn.execute("UPDATE orders SET status='refund_processing' WHERE id=? AND tenant_id=?",
                     (order_id, ctx.tenant_id))
        conn.execute(
            "INSERT INTO audit_logs(trace_id,actor_id,action,detail_json) VALUES(?,?,?,?)",
            (new_id("trace"), ctx.user_id, "refund_mock_submitted",
             dumps({"refund_id": rid, "tenant_id": ctx.tenant_id, "order_id": order_id,
                    "amount": current["amount"], "status": "accepted", "reason": reason})),
        )
        row = conn.execute("SELECT * FROM refund_requests WHERE id=?", (rid,)).fetchone()
        return current, {**dict(row), "idempotent_reuse": False}
