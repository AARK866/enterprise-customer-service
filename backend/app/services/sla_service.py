"""Day 09: tenant-scoped SLA monitoring and idempotent alert recording."""
from datetime import datetime, timezone
from math import floor

from app.core.security import SecurityContext
from app.db.database import connect, dumps
from app.services.tasking import new_id

WARNING_MINUTES = 10
ACTIVE_STATUSES = ("open", "in_progress")
SLA_STATES = ("overdue", "warning", "normal", "invalid_deadline")
PRIORITY_RANK = {"P0": 0, "P1": 1, "P2": 2, "P3": 3}


def utc_now():
    return datetime.now(timezone.utc)


def _require_staff(ctx: SecurityContext):
    if ctx.role not in {"agent", "admin"}:
        raise PermissionError("SLA_STAFF_ROLE_REQUIRED")


def _as_utc(value):
    """Old tickets use server-local naive timestamps; accept offset-aware ones too."""
    if not isinstance(value, str) or not ("T" in value or " " in value):
        raise ValueError("SLA deadline must include a time")
    return datetime.fromisoformat(value).astimezone(timezone.utc)


def assess_deadline(deadline, now: datetime) -> dict:
    """A pure SLA check. Exactly due is overdue; invalid dates need manual review."""
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    try:
        due = _as_utc(deadline)
        remaining = (due - now).total_seconds()
    except (ValueError, TypeError, OverflowError, OSError):
        return {"sla_state": "invalid_deadline", "remaining_seconds": None, "deadline_utc": None}

    state = "overdue" if remaining <= 0 else "warning" if remaining <= WARNING_MINUTES * 60 else "normal"
    return {
        "sla_state": state,
        # Round away from zero for a positive subsecond remaining time.
        "remaining_seconds": max(1, floor(remaining)) if remaining > 0 else floor(remaining),
        "deadline_utc": due.isoformat(),
    }


def _active_tickets(conn, tenant_id: str | None):
    sql = "SELECT * FROM tickets WHERE status IN (?,?)"
    args = list(ACTIVE_STATUSES)
    if tenant_id is not None:
        sql += " AND tenant_id=?"
        args.append(tenant_id)
    return [dict(row) for row in conn.execute(sql, args)]


def _rank(item):
    return (
        0 if item["sla_state"] == "overdue" else 1,
        PRIORITY_RANK.get(item["priority"], 4),
        item["deadline_utc"] is None,
        item["deadline_utc"] or "",
        item["id"],
    )


def _snapshot(ctx):
    _require_staff(ctx)
    with connect() as conn:
        now = utc_now()
        tickets = _active_tickets(conn, ctx.tenant_id)
    items = [{**ticket, **assess_deadline(ticket["sla_due_at"], now)} for ticket in tickets]
    counts = {state: 0 for state in SLA_STATES}
    for item in items:
        counts[item["sla_state"]] += 1
    return now, items, counts


def overview(ctx):
    now, items, counts = _snapshot(ctx)
    return {"as_of": now.isoformat(), "warning_minutes": WARNING_MINUTES,
            "active": len(items), **counts}


def priority_queue(ctx, state=None, limit=20, offset=0):
    now, items, _ = _snapshot(ctx)
    if state:
        items = [item for item in items if item["sla_state"] == state]
    items.sort(key=_rank)
    return {"as_of": now.isoformat(), "total": len(items), "limit": limit,
            "offset": offset, "items": items[offset:offset + limit]}


def list_alerts(ctx, alert_type=None, limit=20, offset=0):
    _require_staff(ctx)
    where = "WHERE tenant_id=?"
    args = [ctx.tenant_id]
    if alert_type:
        where += " AND alert_type=?"
        args.append(alert_type)
    with connect() as conn:
        conn.execute("BEGIN")
        total = conn.execute("SELECT COUNT(*) FROM sla_alerts " + where, args).fetchone()[0]
        rows = conn.execute(
            "SELECT * FROM sla_alerts " + where + " ORDER BY id DESC LIMIT ? OFFSET ?",
            [*args, limit, offset],
        )
        return {"total": total, "limit": limit, "offset": offset,
                "items": [dict(row) for row in rows]}


def _scan(tenant_id, actor_id):
    """Use one write transaction for observation, deduplication and audit."""
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        now = utc_now()
        tickets = _active_tickets(conn, tenant_id)
        result = {"as_of": now.isoformat(), "scanned": len(tickets), "created": 0,
                  "duplicates": 0, "invalid_deadline": 0}
        for ticket in tickets:
            assessment = assess_deadline(ticket["sla_due_at"], now)
            state = assessment["sla_state"]
            if state == "invalid_deadline":
                result["invalid_deadline"] += 1
            if state not in {"warning", "overdue"}:
                continue
            cur = conn.execute(
                """INSERT INTO sla_alerts
                   (tenant_id,ticket_id,deadline_utc,alert_type,priority,remaining_seconds,created_at)
                   VALUES(?,?,?,?,?,?,?)
                   ON CONFLICT(tenant_id,ticket_id,deadline_utc,alert_type) DO NOTHING""",
                (ticket["tenant_id"], ticket["id"], assessment["deadline_utc"], state,
                 ticket["priority"], assessment["remaining_seconds"], now.isoformat()),
            )
            if cur.rowcount == 0:
                result["duplicates"] += 1
                continue
            result["created"] += 1
            conn.execute(
                "INSERT INTO audit_logs(trace_id,actor_id,action,detail_json) VALUES(?,?,?,?)",
                (new_id("trace"), actor_id, "sla_alert_created", dumps({
                    "alert_id": cur.lastrowid, "ticket_id": ticket["id"],
                    "tenant_id": ticket["tenant_id"], "alert_type": state,
                    "deadline_utc": assessment["deadline_utc"], "priority": ticket["priority"],
                })),
            )
        return result


def scan_tenant(ctx):
    _require_staff(ctx)
    return _scan(ctx.tenant_id, ctx.user_id)


def scan_all_tenants():
    """Internal Worker entry point; not exported as an HTTP operation."""
    return _scan(None, "system:sla-worker")
