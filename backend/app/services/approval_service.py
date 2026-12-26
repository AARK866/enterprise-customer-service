"""Day 10: role-bound human review and atomic task transitions."""
from app.core.security import SecurityContext
from app.db.database import connect, dumps, loads

APPROVER_ROLES = {"refund_specialist", "service_manager"}
REVIEW_READ_ROLES = APPROVER_ROLES | {"agent", "admin"}


class ApprovalConflict(Exception):
    """Decision no longer applicable to the current approval chain."""


def _require_reader(ctx):
    if ctx.role not in REVIEW_READ_ROLES:
        raise PermissionError("STAFF_ROLE_REQUIRED")


def _chain(conn, task_id):
    return [dict(r) for r in conn.execute(
        "SELECT * FROM approval_records WHERE task_id=? ORDER BY sequence_no,id", (task_id,)
    )]


def _decision_block(ctx, row, chain, task_status, requester):
    if ctx.role != row["approver_role"] or ctx.role not in APPROVER_ROLES:
        return "APPROVER_ROLE_REQUIRED"
    if not ctx.user_id.strip() or ctx.user_id == requester:
        return "SELF_APPROVAL_FORBIDDEN"
    if row["status"] != "pending" or task_status != "waiting_approval":
        return "APPROVAL_NOT_PENDING"
    if any(r["sequence_no"] < row["sequence_no"] and r["status"] != "approved" for r in chain):
        return "PREVIOUS_APPROVAL_REQUIRED"
    if any(r["status"] == "approved" and r["approver_user_id"] == ctx.user_id for r in chain):
        return "DISTINCT_APPROVER_REQUIRED"
    return None


def list_approvals(ctx: SecurityContext, status=None, actionable=False):
    _require_reader(ctx)
    with connect() as conn:
        conn.execute("BEGIN")
        rows = [dict(r) for r in conn.execute(
            """SELECT a.*, t.status AS task_status,t.user_id AS requester_user_id,
                      t.result_json AS task_result_json
               FROM approval_records a JOIN tasks t ON t.id=a.task_id
               WHERE t.tenant_id=? AND t.intent='refund'
               ORDER BY t.created_at DESC,t.id,a.sequence_no,a.id""", (ctx.tenant_id,)
        )]
    groups = {}
    for row in rows:
        groups.setdefault(row["task_id"], []).append(row)
    results = []
    for row in rows:
        block = _decision_block(ctx, row, groups[row["task_id"]], row["task_status"], row["requester_user_id"])
        snapshot = loads(row.pop("task_result_json"), {})
        prior = snapshot.get("assessment") if isinstance(snapshot, dict) else None
        prior = prior if isinstance(prior, dict) else {}
        risk = prior.get("risk")
        risk = risk if isinstance(risk, dict) else {}
        item = {**row, "amount": prior.get("amount"), "risk_level": risk.get("risk_level"),
                "risk_reasons": risk.get("reasons") if isinstance(risk.get("reasons"), list) else [],
                "can_decide": block is None, "blocked_reason": block}
        if (status is None or row["status"] == status) and (not actionable or item["can_decide"]):
            results.append(item)
    return results


def decide_approval(ctx: SecurityContext, approval_id, decision, comment, supplied_actor=None):
    _require_reader(ctx)
    if supplied_actor is not None and supplied_actor != ctx.user_id:
        raise PermissionError("APPROVER_ID_MISMATCH")
    if decision not in {"approved", "rejected"} or not (1 <= len(comment.strip()) <= 500):
        raise ValueError("INVALID_APPROVAL_DECISION")
    comment = comment.strip()
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            """SELECT a.*,t.status AS task_status,t.user_id AS requester_user_id,t.trace_id,t.result_json
               FROM approval_records a JOIN tasks t ON t.id=a.task_id
               WHERE a.id=? AND t.tenant_id=? AND t.intent='refund'""", (approval_id, ctx.tenant_id)
        ).fetchone()
        if row is None:
            raise LookupError("APPROVAL_NOT_FOUND")
        chain = _chain(conn, row["task_id"])
        block = _decision_block(ctx, row, chain, row["task_status"], row["requester_user_id"])
        if block in {"APPROVER_ROLE_REQUIRED", "SELF_APPROVAL_FORBIDDEN", "DISTINCT_APPROVER_REQUIRED"}:
            raise PermissionError(block)
        if block:
            raise ApprovalConflict(block)
        conn.execute(
            """UPDATE approval_records SET status=?,approver_user_id=?,decided_by_role=?,comment=?,
               updated_at=CURRENT_TIMESTAMP WHERE id=?""", (decision, ctx.user_id, ctx.role, comment, approval_id)
        )
        cancelled = []
        if decision == "rejected":
            cancelled = [r["id"] for r in chain if r["id"] != approval_id and r["status"] == "pending"]
            conn.execute(
                """UPDATE approval_records SET status='cancelled',updated_at=CURRENT_TIMESTAMP
                   WHERE task_id=? AND status='pending'""", (row["task_id"],)
            )
        allrows = _chain(conn, row["task_id"])
        resume = decision == "rejected" or all(r["status"] == "approved" for r in allrows)
        task_status = "resume_pending" if resume else "waiting_approval"
        if resume:
            conn.execute(
                """UPDATE tasks SET status='resume_pending',current_step='approval_resume',
                   updated_at=CURRENT_TIMESTAMP WHERE id=?""", (row["task_id"],)
            )
        snapshot = loads(row["result_json"], {})
        assessment = snapshot.get("assessment") if isinstance(snapshot, dict) else None
        detail = {"approval_id": approval_id, "task_id": row["task_id"], "tenant_id": ctx.tenant_id,
                  "sequence_no": row["sequence_no"], "decision": decision, "approver_role": ctx.role,
                  "comment": comment, "cancelled_approval_ids": cancelled, "task_status": task_status,
                  "assessment_at_decision": assessment}
        conn.execute("INSERT INTO audit_logs(trace_id,actor_id,action,detail_json) VALUES(?,?,?,?)",
                     (row["trace_id"],ctx.user_id,"approval_decided",dumps(detail)))
        # Customer-visible events omit internal reviewer identity and comment.
        conn.execute("INSERT INTO task_events(task_id,event_type,payload_json) VALUES(?,?,?)",
                     (row["task_id"],"approval_decided",dumps({
                         "approval_id": approval_id, "decision": decision,
                         "approver_role": ctx.role, "sequence_no": row["sequence_no"], "status": task_status,
                     })))
        if resume:
            conn.execute("INSERT INTO task_events(task_id,event_type,payload_json) VALUES(?,?,?)",
                         (row["task_id"],"approval_resume_queued",dumps({"status": task_status})))
        return {"approval":next(r for r in allrows if r["id"] == approval_id), "all":allrows,
                "task_status":task_status}


def verified_approval_chain(rows, task, prior):
    """Legacy or inconsistent approvals cannot authorize new money operations."""
    if not isinstance(prior, dict) or not rows:
        return False
    roles = prior.get("approval_chain")
    if not isinstance(roles, list) or roles not in [
        ["refund_specialist"], ["refund_specialist", "service_manager"]
    ]:
        return False
    if [r["approver_role"] for r in rows] != roles:
        return False
    if [r["sequence_no"] for r in rows] != list(range(1, len(roles) + 1)):
        return False
    actors = [r.get("approver_user_id") for r in rows]
    return (
        all(r["status"] == "approved" and r["order_id"] == task["payload"]["order_id"]
            and r.get("decided_by_role") == r["approver_role"] for r in rows)
        and all(isinstance(actor,str) and actor.strip() and actor != task["user_id"] for actor in actors)
        and len(set(actors)) == len(actors)
    )
