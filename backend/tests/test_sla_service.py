"""Day 09: SLA boundaries, tenant isolation, idempotency and atomic history."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.core.security import SecurityContext
from app.db.database import execute, fetch_all, fetch_one
from app.db.schema import init_schema
from app.main import app
from app.services import sla_service as sla

NOW = datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)
STAFF = {"x-user-id": "agent-demo", "x-user-role": "agent", "x-tenant-id": "TENANT-A"}
CTX = SecurityContext("agent-demo", "TENANT-A", "agent")
BASE = "/api/v1"


def ticket(id, seconds, priority="P3", status="open", tenant="TENANT-A", deadline=None):
    due = (NOW + timedelta(seconds=seconds)).isoformat() if deadline is None else deadline
    execute(
        """INSERT INTO tickets(id,tenant_id,user_id,category,priority,status,description,
           assigned_group,sla_due_at,source) VALUES(?,?,?,?,?,?,?,?,?,?)""",
        (id, tenant, "U1001", "after_sales", priority, status, "测试SLA工单",
         "customer_service", due, "customer"),
    )


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_path", str(tmp_path / "sla.db"))
    monkeypatch.setattr(sla, "utc_now", lambda: NOW)
    with TestClient(app) as c:
        ticket("late", -60)
        ticket("urgent", 3600, "P0")
        ticket("soon", 600, "P1", "in_progress")
        ticket("normal", 601, "P2")
        ticket("bad", 0, deadline="invalid")
        ticket("resolved", -60, status="resolved")
        ticket("closed", -60, status="closed")
        ticket("cancelled", -60, status="cancelled")
        ticket("other-tenant", -60, tenant="TENANT-B")
        yield c


@pytest.mark.parametrize("seconds,state", [
    (-1, "overdue"), (0, "overdue"), (0.5, "warning"),
    (600, "warning"), (601, "normal"),
])
def test_exact_boundaries(seconds, state):
    result = sla.assess_deadline((NOW + timedelta(seconds=seconds)).isoformat(), NOW)
    assert result["sla_state"] == state
    assert result["remaining_seconds"] == (1 if seconds == 0.5 else seconds)


@pytest.mark.parametrize("deadline", [None, "", "garbage", "2026-12-27", "2026-02-30T12:00:00"])
def test_invalid_deadline(deadline):
    assert sla.assess_deadline(deadline, NOW) == {
        "sla_state": "invalid_deadline", "remaining_seconds": None, "deadline_utc": None,
    }


def test_legacy_local_timestamp_and_equivalent_offset():
    local = NOW.astimezone().replace(tzinfo=None).isoformat()
    offset = NOW.astimezone(timezone(timedelta(hours=8))).isoformat()
    assert sla.assess_deadline(local, NOW) == sla.assess_deadline(offset, NOW)


def test_overview_read_only(client):
    response = client.get(BASE + "/sla/overview", headers=STAFF)
    assert response.status_code == 200
    assert response.json() == {
        "as_of": NOW.isoformat(), "warning_minutes": 10, "active": 5,
        "normal": 2, "warning": 1, "overdue": 1, "invalid_deadline": 1,
    }
    assert fetch_all("SELECT * FROM sla_alerts") == []


def test_queue_order_and_route_precedence(client):
    response = client.get(BASE + "/tickets/priority-queue", headers=STAFF)
    assert response.status_code == 200
    assert [x["id"] for x in response.json()["items"]] == ["late", "urgent", "soon", "normal", "bad"]
    response = client.get(BASE + "/tickets/late", headers=STAFF)
    assert response.status_code == 200
    assert response.json()["id"] == "late"


def test_queue_filter_and_paging(client):
    response = client.get(BASE + "/tickets/priority-queue?limit=2&offset=1", headers=STAFF).json()
    assert response["total"] == 5
    assert [x["id"] for x in response["items"]] == ["urgent", "soon"]
    response = client.get(BASE + "/tickets/priority-queue?state=warning", headers=STAFF).json()
    assert response["total"] == 1
    assert response["items"][0]["id"] == "soon"


@pytest.mark.parametrize("role", ["customer", "guest"])
@pytest.mark.parametrize("method,path", [
    ("GET", "/sla/overview"), ("GET", "/sla/alerts"), ("POST", "/sla/scan"),
    ("GET", "/tickets/priority-queue"),
])
def test_staff_only(client, role, method, path):
    response = client.request(method, BASE + path, headers={**STAFF, "x-user-role": role})
    assert response.status_code == 403
    assert fetch_all("SELECT * FROM sla_alerts") == []


def test_admin_and_tenant_isolation(client):
    headers = {**STAFF, "x-user-role": "admin", "x-tenant-id": "TENANT-B"}
    assert client.get(BASE + "/sla/overview", headers=headers).json()["active"] == 1
    assert client.post(BASE + "/sla/scan", headers=headers).json()["created"] == 1
    assert client.get(BASE + "/sla/alerts", headers=STAFF).json()["total"] == 0
    assert client.get(BASE + "/sla/alerts", headers=headers).json()["items"][0]["ticket_id"] == "other-tenant"


def test_scan_idempotent_and_no_ticket_mutation(client):
    before = fetch_all("SELECT * FROM tickets ORDER BY id")
    first = client.post(BASE + "/sla/scan", headers=STAFF).json()
    second = client.post(BASE + "/sla/scan", headers=STAFF).json()
    assert (first["created"], second["created"], second["duplicates"]) == (2, 0, 2)
    assert first["invalid_deadline"] == 1
    assert len(fetch_all("SELECT * FROM audit_logs WHERE action='sla_alert_created'")) == 2
    assert fetch_all("SELECT * FROM tickets ORDER BY id") == before
    page = client.get(BASE + "/sla/alerts?alert_type=overdue&limit=1", headers=STAFF).json()
    assert page["total"] == 1 and page["items"][0]["ticket_id"] == "late"


def test_warning_becomes_overdue(client, monkeypatch):
    sla.scan_tenant(CTX)
    monkeypatch.setattr(sla, "utc_now", lambda: NOW + timedelta(seconds=600))
    # The normal ticket (601 seconds at start) now enters the warning window too.
    assert sla.scan_tenant(CTX)["created"] == 2
    assert {r["alert_type"] for r in fetch_all("SELECT * FROM sla_alerts WHERE ticket_id='soon'")} == {"warning", "overdue"}


def test_changed_deadline_new_event_and_equivalent_offset_not_duplicate(client):
    sla.scan_tenant(CTX)
    equivalent = (NOW + timedelta(seconds=600)).astimezone(timezone(timedelta(hours=8))).isoformat()
    execute("UPDATE tickets SET sla_due_at=? WHERE id='soon'", (equivalent,))
    assert sla.scan_tenant(CTX)["created"] == 0
    execute("UPDATE tickets SET sla_due_at=? WHERE id='soon'", ((NOW + timedelta(seconds=300)).isoformat(),))
    assert sla.scan_tenant(CTX)["created"] == 1


def test_resolved_ticket_leaves_queue_but_history_remains(client):
    sla.scan_tenant(CTX)
    execute("UPDATE tickets SET status='resolved' WHERE id='late'")
    assert sla.overview(CTX)["overdue"] == 0
    assert "late" not in [row["id"] for row in sla.priority_queue(CTX)["items"]]
    assert sla.list_alerts(CTX, "overdue")["total"] == 1
    assert sla.scan_tenant(CTX)["created"] == 0


def test_concurrent_manual_and_worker_scan(client):
    with ThreadPoolExecutor(2) as pool:
        a = pool.submit(sla.scan_tenant, CTX)
        b = pool.submit(sla.scan_all_tenants)
        assert a.result()["created"] + b.result()["created"] == 3
    assert len(fetch_all("SELECT * FROM sla_alerts")) == 3
    assert len(fetch_all("SELECT * FROM audit_logs WHERE action='sla_alert_created'")) == 3


def test_audit_failure_rolls_back(client):
    execute("""CREATE TRIGGER reject_sla_audit BEFORE INSERT ON audit_logs
             WHEN NEW.action='sla_alert_created'
             BEGIN SELECT RAISE(ABORT,'test audit failure'); END""")
    with TestClient(app, raise_server_exceptions=False) as c:
        assert c.post(BASE + "/sla/scan", headers=STAFF).status_code == 500
    assert fetch_all("SELECT * FROM sla_alerts") == []


def test_missing_deadline_in_queue_and_migration_reentry(client):
    execute("UPDATE tickets SET sla_due_at=NULL WHERE id='bad'")
    init_schema()
    assert fetch_one("SELECT id FROM tickets WHERE id='late'")["id"] == "late"
    item = client.get(BASE + "/tickets/priority-queue?state=invalid_deadline", headers=STAFF).json()["items"][0]
    assert item["sla_due_at"] is None
    assert item["remaining_seconds"] is None


@pytest.mark.parametrize("path", [
    "/sla/alerts?limit=0", "/sla/alerts?alert_type=other",
    "/tickets/priority-queue?offset=-1", "/tickets/priority-queue?state=other",
])
def test_invalid_query_parameters(client, path):
    assert client.get(BASE + path, headers=STAFF).status_code == 422


def test_migration_adds_alert_table_without_losing_tickets(client):
    execute("DROP TABLE sla_alerts")
    init_schema()
    assert fetch_one("SELECT id FROM tickets WHERE id='late'")["id"] == "late"
    assert sla.scan_tenant(CTX)["created"] == 2


def test_demo_script_is_non_destructive(client, monkeypatch):
    from app.scripts_sla_demo import add_sla_demo
    monkeypatch.setattr(settings, "mock_mode", True)
    execute("INSERT INTO customers VALUES(?,?,?,?,?,?,?,?)",
            ("U1001", "TENANT-DEMO", "demo", "normal", 100, 0, 0, 0))
    before = fetch_all("SELECT * FROM tickets ORDER BY id")
    assert add_sla_demo() == 3
    assert add_sla_demo() == 0
    assert fetch_all("SELECT * FROM tickets WHERE source != 'sla_demo' ORDER BY id") == before
    assert len(fetch_all("SELECT * FROM tickets WHERE source='sla_demo'")) == 3
    monkeypatch.setattr(settings, "mock_mode", False)
    with pytest.raises(RuntimeError):
        add_sla_demo()


def test_worker_scans_at_startup_and_between_busy_tasks(client, monkeypatch):
    from app import worker
    from types import SimpleNamespace
    scans = []
    calls = []
    clock = iter([0, 0, 0, 20, 60, 60, 61])
    monkeypatch.setattr(worker, "time", SimpleNamespace(monotonic=lambda: next(clock)))
    monkeypatch.setattr(worker, "scan_all_tenants", lambda: scans.append("scan"))

    def busy_task():
        calls.append("task")
        if len(calls) == 4:
            raise SystemExit
        return True

    monkeypatch.setattr(worker, "run_once", busy_task)
    with pytest.raises(SystemExit):
        worker.run_forever()
    assert scans == ["scan", "scan"]
    assert len(calls) == 4


def test_worker_scan_failure_does_not_prevent_task_execution(client, monkeypatch):
    from app import worker
    calls = []

    def failing_scan():
        raise RuntimeError("simulated scan failure")

    def task():
        calls.append("task")
        raise SystemExit

    monkeypatch.setattr(worker, "scan_all_tenants", failing_scan)
    monkeypatch.setattr(worker, "run_once", task)
    with pytest.raises(SystemExit):
        worker.run_forever()
    assert calls == ["task"]
