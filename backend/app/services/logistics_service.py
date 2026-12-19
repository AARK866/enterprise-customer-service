"""Day 05: permission-scoped logistics lookup and deterministic assessment."""

from app.core.security import SecurityContext
from app.db.database import fetch_one
from app.services.order_query import query_order
from app.services.tools import create_ticket_with_result

STALE_THRESHOLD_HOURS = 24
EXCEPTION_STATUSES = {"exception", "delivery_failed", "lost"}


def _valid_hours(value):
    """SQLite may contain NULL or non-integers because the schema is permissive."""
    return value if type(value) is int and value >= 0 else None


def assess_logistics(shipment_status: str, logistics: dict | None) -> dict:
    """Judge only the stored snapshot, not the user's description or the LLM."""
    def result(classification, reason, message):
        return {
            "classification": classification,
            "reason_code": reason,
            "threshold_hours": STALE_THRESHOLD_HOURS,
            "message": message,
        }

    if logistics is None:
        if shipment_status == "not_shipped":
            return result("not_shipped", "NOT_SHIPPED", "订单尚未发货。")
        return result("unknown", "MISSING_LOGISTICS", "暂无物流记录，无法确认运输状态。")

    status = logistics.get("status")
    hours = _valid_hours(logistics.get("last_update_hours"))
    if status == "delivered":
        return result("delivered", "DELIVERED", "物流已签收。")
    if status == "not_shipped":
        return result("not_shipped", "NOT_SHIPPED", "订单尚未发货。")
    if status in EXCEPTION_STATUSES:
        return result("abnormal", "CARRIER_EXCEPTION", f"物流记录显示异常状态：{status}。")
    if status != "in_transit":
        return result("unknown", "UNKNOWN_LOGISTICS_STATUS", "物流状态未知，暂不自动建单。")
    if hours is None:
        return result("unknown", "INVALID_UPDATE_HOURS", "物流更新时间数据缺失或无效，暂不自动建单。")
    if hours >= STALE_THRESHOLD_HOURS:
        return result("abnormal", "STALE_LOGISTICS", f"运输中已 {hours} 小时未更新，达到 {STALE_THRESHOLD_HOURS} 小时异常阈值。")
    return result("normal", "IN_TRANSIT", f"运输中，距上次更新 {hours} 小时，未达到异常阈值。")


def _lookup(order_id: str, ctx: SecurityContext) -> tuple[dict, dict]:
    if ctx.role not in {"customer", "agent", "admin"}:
        raise PermissionError("LOGISTICS_ROLE_NOT_ALLOWED")
    order = query_order(order_id, ctx)
    row = fetch_one("SELECT * FROM logistics WHERE order_id=?", (order["id"],))
    shipment_status = order["shipment_status"] or "unknown"
    assessment = assess_logistics(shipment_status, row)
    # Preserve the original logistics keys for direct_tool consumers.
    snapshot = None if row is None else {
        **row,
        "status": row["status"] or "unknown",
        "last_update_hours": _valid_hours(row["last_update_hours"]),
    }
    return order, {
        "order_id": order["id"],
        "shipment_status": shipment_status,
        "tracking_no": order["tracking_no"],
        "logistics": snapshot,
        "assessment": assessment,
    }


def lookup_logistics(order_id: str, ctx: SecurityContext) -> dict:
    """Read-only endpoint: never creates a ticket, even when abnormal."""
    _, result = _lookup(order_id, ctx)
    return result


def handle_logistics_query(order_id: str, ctx: SecurityContext) -> dict:
    """Conversational tool: automatically handle a confirmed anomaly."""
    order, result = _lookup(order_id, ctx)
    assessment = result["assessment"]
    ticket = None
    created = False
    answer = assessment["message"]
    snapshot = result["logistics"]
    if snapshot and snapshot["last_event"]:
        answer += f" 最后物流节点：{snapshot['last_event']}。"

    if assessment["classification"] == "abnormal":
        # Staff may query in-tenant orders; the ticket belongs to the order's
        # customer, not the staff identity. Authorization already ran above.
        owner_ctx = SecurityContext(order["user_id"], order["tenant_id"], "customer")
        ticket, created = create_ticket_with_result(
            owner_ctx,
            order["id"],
            "logistics_abnormal",
            f"订单 {order['id']}：{answer}",
            source="agent",
        )
        if created:
            answer += f" 已创建物流异常工单 {ticket['id']}。"
        else:
            answer += f" 已复用处理中或待受理的物流异常工单 {ticket['id']}，不重复创建。"

    return {
        **result,
        "mode": "direct_tool",
        "intent": "logistics_query",
        "ticket": ticket,
        "ticket_created": created,
        "answer": answer,
    }
