"""Day 04: lifecycle, authorization, idempotency and atomic audit tests."""

from concurrent.futures import ThreadPoolExecutor
import json

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.db.database import execute, fetch_all, fetch_one
from app.main import app


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_path", str(tmp_path / "day04.db"))
    monkeypatch.setattr(settings, "mock_mode", True)
    with TestClient(app) as test_client:
        execute(
            "INSERT INTO customers VALUES (?,?,?,?,?,?,?,?)",
            ("U1001", "TENANT-A", "测试客户", "normal", 100, 0, 0, 0),
        )
        for ticket_id, tenant, status in (
            ("T-A", "TENANT-A", "open"),
            ("T-B", "TENANT-B", "open"),
            ("T-OLD", "TENANT-A", "resolved"),
            ("T-CANCELLED", "TENANT-A", "cancelled"),
        ):
            execute(
                """INSERT INTO tickets(id,tenant_id,user_id,order_id,category,priority,
                   status,description,assigned_group,sla_due_at,source)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                (ticket_id, tenant, "U1001", None, "after_sales", "P3", status,
                 "测试工单描述", "customer_service", "2026-12-20T12:00:00", "customer"),
            )
        yield test_client


def headers(role="agent", tenant="TENANT-A"):
    return {
        "x-user-id": "agent-demo" if role != "customer" else "U1001",
        "x-user-role": role,
        "x-tenant-id": tenant,
    }


def patch(client, before, after, ticket_id="T-A", role="agent"):
    return client.patch(
        f"/api/v1/tickets/{ticket_id}/status",
        json={"expected_status": before, "status": after},
        headers=headers(role),
    )


def current_status(ticket_id="T-A"):
    return fetch_one("SELECT status FROM tickets WHERE id=?", (ticket_id,))["status"]


def audits():
    return fetch_all("SELECT * FROM audit_logs WHERE action='ticket_status_changed' ORDER BY id")


def test_complete_lifecycle_and_audit(client):
    for before, after in [("open", "in_progress"), ("in_progress", "resolved"), ("resolved", "closed")]:
        result = patch(client, before, after)
        assert result.status_code == 200
        assert result.json()["changed"] is True
        assert result.json()["ticket"]["status"] == after
        assert current_status() == after
    rows = audits()
    assert len(rows) == 3
    assert len({r["trace_id"] for r in rows}) == 3
    assert rows[0]["actor_id"] == "agent-demo"
    assert json.loads(rows[0]["detail_json"]) == {
        "ticket_id": "T-A", "tenant_id": "TENANT-A",
        "from_status": "open", "to_status": "in_progress", "actor_role": "agent",
    }
    detail = client.get("/api/v1/tickets/T-A", headers=headers("customer"))
    assert detail.json()["status"] == "closed"


def test_admin_can_accept_ticket(client):
    assert patch(client, "open", "in_progress", role="admin").status_code == 200


def test_customer_cannot_modify_even_own_ticket(client):
    result = patch(client, "open", "in_progress", role="customer")
    assert result.status_code == 403
    assert current_status() == "open"
    assert audits() == []


def test_unknown_role_denied(client):
    assert patch(client, "open", "in_progress", role="guest").status_code == 403


def test_cross_tenant_denied(client):
    assert patch(client, "open", "in_progress", ticket_id="T-B").status_code == 404
    assert current_status("T-B") == "open"
    assert audits() == []


def test_missing_ticket(client):
    assert patch(client, "open", "in_progress", ticket_id="missing").status_code == 404


@pytest.mark.parametrize("before,after", [
    ("open", "resolved"), ("open", "closed"), ("open", "open"),
    ("open", "cancelled"),
])
def test_illegal_transition(client, before, after):
    result = patch(client, before, after)
    assert result.status_code == 409
    assert result.json()["detail"] == "INVALID_TICKET_TRANSITION"
    assert current_status() == "open"
    assert audits() == []


def test_closed_cannot_reopen(client):
    execute("UPDATE tickets SET status='closed' WHERE id='T-A'")
    assert patch(client, "closed", "open").status_code == 409
    assert current_status() == "closed"


def test_cancelled_is_read_only(client):
    assert patch(client, "cancelled", "open", ticket_id="T-CANCELLED").status_code == 409


def test_existing_resolved_ticket_can_close(client):
    result = patch(client, "resolved", "closed", ticket_id="T-OLD")
    assert result.status_code == 200


def test_stale_expected_status_conflict(client):
    assert patch(client, "in_progress", "resolved").status_code == 409
    assert current_status() == "open"
    assert audits() == []


def test_retry_same_transition_does_not_duplicate_audit(client):
    assert patch(client, "open", "in_progress").json()["changed"] is True
    repeated = patch(client, "open", "in_progress")
    assert repeated.status_code == 200
    assert repeated.json()["changed"] is False
    assert len(audits()) == 1


def test_concurrent_same_transition_only_changes_once(client):
    with ThreadPoolExecutor(max_workers=2) as pool:
        replies = list(pool.map(lambda _: patch(client, "open", "in_progress"), range(2)))
    assert [r.status_code for r in replies] == [200, 200]
    assert sorted(r.json()["changed"] for r in replies) == [False, True]
    assert len(audits()) == 1


def test_unknown_status_payload_rejected(client):
    assert patch(client, "open", "unknown").status_code == 422
    assert current_status() == "open"


def test_audit_failure_rolls_back_status(client):
    execute("""
        CREATE TRIGGER reject_status_audit BEFORE INSERT ON audit_logs
        WHEN NEW.action = 'ticket_status_changed'
        BEGIN SELECT RAISE(ABORT, 'simulated audit failure'); END
    """)
    with TestClient(app, raise_server_exceptions=False) as failing_client:
        result = patch(failing_client, "open", "in_progress")
    assert result.status_code == 500
    assert current_status() == "open"
    assert audits() == []


def test_in_progress_ticket_is_reused_and_counted_in_dashboard(client):
    assert patch(client, "open", "in_progress").status_code == 200
    response = client.post(
        "/api/v1/tickets",
        headers=headers("customer"),
        json={"category": "after_sales", "description": "同一个售后问题仍然存在"},
    )
    assert response.status_code == 200
    assert response.json()["ticket"]["id"] == "T-A"
    assert response.json()["created"] is False
    assert client.get("/api/v1/dashboard").json()["open_tickets"] == 2
    assert patch(client, "in_progress", "resolved").status_code == 200
    assert client.get("/api/v1/dashboard").json()["open_tickets"] == 1
    created = client.post(
        "/api/v1/tickets",
        headers=headers("customer"),
        json={"category": "after_sales", "description": "现在出现了另一个售后问题"},
    )
    assert created.status_code == 201
    assert created.json()["ticket"]["id"] != "T-A"
