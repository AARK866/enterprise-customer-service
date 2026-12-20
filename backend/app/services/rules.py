"""Deterministic refund eligibility, risk and decision rules (Day 06)."""
import math

HIGH_AMOUNT = 5000
VIP_HIGH_VALUE = 10000
RECENT_REFUNDS = 2
NEW_ACCOUNT_DAYS = 30

REASON_MESSAGES = {
    "DUPLICATE_REFUND_REQUEST": "该订单已存在退款记录，不会重复退款。",
    "ORDER_NOT_PAID": "订单未支付或支付状态异常，不支持自动退款。",
    "ORDER_STATUS_NOT_REFUNDABLE": "订单状态不满足自动退款条件，需要人工核实。",
    "INVALID_REFUND_AMOUNT": "订单金额无效，需要人工核实。",
    "RETURN_FLOW_REQUIRED": "订单已发货或物流状态不明确，需要人工核实退货退款条件。",
    "PAID_NOT_SHIPPED_FULL_REFUND": "已支付且未发货，符合全额退款的基本条件。",
}


def valid_amount(value):
    return type(value) in (int, float) and math.isfinite(value) and value > 0


def refund_eligibility(order, refunds):
    # Preserve the old pure-rule contract for callers providing partial
    # dictionaries; DB-backed entrypoints always supply amount and status.
    if refunds:
        reason = "DUPLICATE_REFUND_REQUEST"
    elif order.get("payment_status") != "paid":
        reason = "ORDER_NOT_PAID"
    elif order.get("shipment_status") != "not_shipped":
        reason = "RETURN_FLOW_REQUIRED"
    elif "status" in order and order["status"] != "paid":
        reason = "ORDER_STATUS_NOT_REFUNDABLE"
    elif "amount" in order and not valid_amount(order["amount"]):
        reason = "INVALID_REFUND_AMOUNT"
    else:
        reason = "PAID_NOT_SHIPPED_FULL_REFUND"
    return {"eligible": reason == "PAID_NOT_SHIPPED_FULL_REFUND",
            "reason": reason, "message": REASON_MESSAGES[reason]}


def refund_risk(order, customer, eligibility):
    if eligibility.get("reason") == "DUPLICATE_REFUND_REQUEST":
        return {"score": 100, "risk_level": "high", "reasons": ["DUPLICATE_REFUND"]}

    score, reasons = 0, []
    amount = order.get("amount")
    if not valid_amount(amount):
        score += 60
        reasons.append("INVALID_AMOUNT")
    elif amount >= HIGH_AMOUNT:
        score += 60
        reasons.append("HIGH_AMOUNT")
        if customer.get("vip_level") == "vip" and amount >= VIP_HIGH_VALUE:
            score += 20
            reasons.append("VIP_HIGH_VALUE")

    for field, threshold, predicate, reason in (
        ("recent_refund_count", RECENT_REFUNDS, lambda v, t: v >= t, "FREQUENT_REFUNDS"),
        ("account_age_days", NEW_ACCOUNT_DAYS, lambda v, t: v < t, "NEW_ACCOUNT"),
    ):
        if field not in customer:
            continue  # Backward-compatible standalone rule calls.
        value = customer[field]
        if type(value) is not int or value < 0:
            score += 30
            reasons.append("INVALID_" + field.upper())
        elif predicate(value, threshold):
            score += 30
            reasons.append(reason)
    score = min(score, 100)
    return {"score": score, "risk_level": "high" if score >= 50 else "medium" if score >= 20 else "low",
            "reasons": reasons}


def approval_chain(risk):
    return (["refund_specialist", "service_manager"] if risk["risk_level"] == "high"
            else ["refund_specialist"] if risk["risk_level"] == "medium" else [])


def refund_decision(eligibility, risk):
    if not eligibility["eligible"]:
        return "duplicate_blocked" if eligibility["reason"] == "DUPLICATE_REFUND_REQUEST" else "manual_review"
    return "human_approval" if approval_chain(risk) else "auto_refund"
