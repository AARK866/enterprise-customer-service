"""Deterministic complaint triage, permission checks and atomic escalation.

Customer language is a reported signal, never verified evidence. No model is
allowed to change priority, SLA or assignment.
"""
from datetime import datetime, timedelta

from app.core.security import SecurityContext
from app.db.database import connect, dumps
from app.services.logistics_service import assess_logistics
from app.services.tasking import new_id

POLICY_VERSION = "day08-v1"
PRIORITY_ORDER = {"P0": 0, "P1": 1, "P2": 2, "P3": 3}
SLA_MINUTES = {"P0": 15, "P1": 30, "P2": 120, "P3": 480}
GROUP = "complaint_specialist"
ACTIVE = {"open", "in_progress"}
SAFETY_TERMS = ("起火", "冒烟", "触电", "爆炸", "受伤", "安全隐患")
EXPLICIT_TERMS = ("投诉", "举报", "曝光", "12315", "找主管", "转人工")
STRONG_TERMS = ("坏第三次", "再不解决", "再不给", "一直没人处理", "太差", "垃圾",
                "反复故障", "多次出现故障", "态度恶劣", "找主管", "举报", "曝光", "12315")
# Minimal local negation handling, not a general language understanding model.
NEGATIONS = ("不", "没", "没有", "未", "并未", "不会", "不想", "不需要", "不用")


def _mentioned(text, terms):
    for term in terms:
        start = 0
        while (pos := text.find(term, start)) != -1:
            prefix = text[max(0, pos - 4):pos]
            if not any(prefix.endswith(n) for n in NEGATIONS):
                return True
            start = pos + len(term)
    return False


def complaint_signals(text: str) -> dict:
    t = text.lower().strip()
    return {
        "explicit": _mentioned(t, EXPLICIT_TERMS),
        "strong": _mentioned(t, STRONG_TERMS),
        "safety_report": _mentioned(t, SAFETY_TERMS),
    }


def evaluate_complaint(message: str, customer: dict, logistics_result: dict | None = None) -> dict:
    """Return the recommended action. Scores are transparent demo policy."""
    signals = complaint_signals(message)
    score = 0
    reasons = []
    if customer.get("vip_level") == "vip":
        score += 60
        reasons.append("VIP_CUSTOMER")
    count = customer.get("complaint_count_30d")
    if type(count) is int and count >= 2:
        score += 30
        reasons.append("REPEAT_COMPLAINT_HISTORY")
    if signals["strong"]:
        score += 30
        reasons.append("STRONG_COMPLAINT_LANGUAGE")
    if logistics_result and logistics_result.get("classification") == "abnormal":
        score += 20
        reasons.append("VERIFIED_LOGISTICS_ANOMALY")
    if signals["safety_report"]:
        score = 100
        reasons.append("REPORTED_SAFETY_CONCERN")
        recommended = "P0"
    else:
        recommended = "P1" if score >= 60 else "P2" if score >= 20 else "P3"
    score = min(score, 100)
    return {
        "policy_version": POLICY_VERSION,
        "score": score,
        "risk_level": {"P0": "critical", "P1": "high", "P2": "medium", "P3": "low"}[recommended],
        "recommended_priority": recommended,
        "assigned_group": GROUP,
        "sla_minutes": SLA_MINUTES[recommended],
        "reasons": reasons,
        "signals": signals,
    }


def _load_context(conn, ctx, order_id, *, read_only):
    roles = {"customer", "agent", "admin"} if read_only else {"customer"}
    if ctx.role not in roles:
        raise PermissionError("COMPLAINT_ROLE_NOT_ALLOWED")
    owner = ctx.user_id
    logistics = None
    if order_id is not None:
        order = conn.execute("SELECT * FROM orders WHERE id=? AND tenant_id=?",
                             (order_id, ctx.tenant_id)).fetchone()
        if order is None:
            raise ValueError("ORDER_NOT_FOUND")
        owner = order["user_id"]
        if ctx.role == "customer" and owner != ctx.user_id:
            raise PermissionError("ORDER_ACCESS_DENIED")
        snapshot = conn.execute("SELECT * FROM logistics WHERE order_id=?", (order_id,)).fetchone()
        logistics = assess_logistics(order["shipment_status"], dict(snapshot) if snapshot else None)
    elif ctx.role != "customer":
        raise PermissionError("CUSTOMER_ROLE_REQUIRED_FOR_UNLINKED_COMPLAINT")
    customer = conn.execute("SELECT * FROM customers WHERE id=? AND tenant_id=?",
                            (owner, ctx.tenant_id)).fetchone()
    if customer is None:
        raise PermissionError("CUSTOMER_NOT_FOUND")
    return owner, dict(customer), logistics


def assess_complaint(ctx: SecurityContext, order_id: str | None, message: str) -> dict:
    with connect() as conn:
        conn.execute("BEGIN")
        _, customer, logistics = _load_context(conn, ctx, order_id, read_only=True)
        return {"order_id": order_id, **evaluate_complaint(message, customer, logistics)}


def _deadline(priority: str, existing: str | None = None) -> str:
    """An escalation never extends a valid existing deadline."""
    candidate = datetime.now() + timedelta(minutes=SLA_MINUTES[priority])
    if existing:
        try:
            old = datetime.fromisoformat(existing)
            if old.tzinfo is not None:
                old = old.astimezone().replace(tzinfo=None)
            candidate = min(candidate, old)
        except (ValueError, TypeError, OverflowError):
            pass
    return candidate.isoformat(timespec="seconds")


def _audit(conn, ctx, action, details, trace_id=None):
    conn.execute("INSERT INTO audit_logs(trace_id,actor_id,action,detail_json) VALUES(?,?,?,?)",
                 (trace_id or new_id("trace"), ctx.user_id, action,
                  dumps({"tenant_id": ctx.tenant_id, "actor_role": ctx.role, **details})))


def _upgrade(conn, ctx, ticket, target, reason, trace_id=None):
    old = ticket["priority"]
    if old not in PRIORITY_ORDER or target not in PRIORITY_ORDER:
        raise ComplaintConflict("INVALID_PRIORITY")
    due = _deadline(target, ticket["sla_due_at"])
    conn.execute("UPDATE tickets SET priority=?,sla_due_at=?,assigned_group=? WHERE id=? AND tenant_id=?",
                 (target, due, GROUP, ticket["id"], ctx.tenant_id))
    _audit(conn, ctx, "complaint_ticket_escalated", {
        "ticket_id": ticket["id"], "order_id": ticket["order_id"],
        "from_priority": old, "to_priority": target,
        "previous_sla_due_at": ticket["sla_due_at"], "sla_due_at": due,
        "reason": reason,
    }, trace_id)
    return dict(conn.execute("SELECT * FROM tickets WHERE id=?", (ticket["id"],)).fetchone())


class ComplaintConflict(Exception):
    """Stale, invalid or non-active complaint state."""


def create_or_escalate_complaint(ctx: SecurityContext, order_id: str | None,
                                 message: str, source="agent", trace_id=None) -> dict:
    """One active complaint for customer/order; priority may only increase."""
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        owner, customer, logistics = _load_context(conn, ctx, order_id, read_only=False)
        assessment = {"order_id": order_id, **evaluate_complaint(message, customer, logistics)}
        target = assessment["recommended_priority"]
        existing = conn.execute(
            """SELECT * FROM tickets WHERE tenant_id=? AND user_id=? AND order_id IS ?
               AND category='complaint' AND status IN ('open','in_progress')
               ORDER BY CASE priority WHEN 'P0' THEN 0 WHEN 'P1' THEN 1 WHEN 'P2' THEN 2 WHEN 'P3' THEN 3 ELSE 4 END,
                        created_at DESC,id DESC LIMIT 1""",
            (ctx.tenant_id, owner, order_id),
        ).fetchone()
        if existing:
            ticket = dict(existing)
            if ticket["priority"] not in PRIORITY_ORDER:
                raise ComplaintConflict("INVALID_PRIORITY")
            if PRIORITY_ORDER[target] < PRIORITY_ORDER[ticket["priority"]]:
                ticket = _upgrade(conn, ctx, ticket, target, assessment["reasons"], trace_id)
                action = "escalated"
            else:
                action = "reused"
        else:
            tid = new_id("ticket")
            conn.execute("""INSERT INTO tickets
                (id,tenant_id,user_id,order_id,category,priority,status,description,assigned_group,sla_due_at,source)
                VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                (tid, ctx.tenant_id, owner, order_id, "complaint", target, "open", message,
                 GROUP, _deadline(target), source))
            ticket = dict(conn.execute("SELECT * FROM tickets WHERE id=?", (tid,)).fetchone())
            _audit(conn, ctx, "complaint_ticket_created", {
                "ticket_id": tid, "order_id": order_id, "priority": target,
                "reason": assessment["reasons"],
            }, trace_id)
            action = "created"
        return {"ticket": ticket, "assessment": assessment, "action": action, "created": action == "created"}


def escalate_complaint(ctx: SecurityContext, ticket_id: str, expected: str,
                       target: str, reason: str) -> dict:
    """Manual escalation by in-tenant demo staff, never downgrade or reopen."""
    if ctx.role not in {"agent", "admin"}:
        raise PermissionError("COMPLAINT_ESCALATION_ROLE_REQUIRED")
    if (expected not in PRIORITY_ORDER or target not in PRIORITY_ORDER
            or PRIORITY_ORDER[target] >= PRIORITY_ORDER[expected]):
        raise ComplaintConflict("INVALID_PRIORITY_TRANSITION")
    if not reason.strip():
        raise ComplaintConflict("ESCALATION_REASON_REQUIRED")
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM tickets WHERE id=? AND tenant_id=?",
                           (ticket_id, ctx.tenant_id)).fetchone()
        if row is None:
            raise LookupError("TICKET_NOT_FOUND")
        ticket = dict(row)
        if ticket["category"] != "complaint" or ticket["status"] not in ACTIVE:
            raise ComplaintConflict("ACTIVE_COMPLAINT_REQUIRED")
        if ticket["priority"] == target:
            return {"ticket": ticket, "changed": False}
        if ticket["priority"] != expected:
            raise ComplaintConflict("PRIORITY_CONFLICT")
        return {"ticket": _upgrade(conn, ctx, ticket, target, reason.strip()), "changed": True}
