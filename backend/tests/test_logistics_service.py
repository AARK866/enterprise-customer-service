"""Day 05: exercise real SQLite transactions and both logistics entrypoints."""

import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import settings
from app.db.database import execute, fetch_all
from app.main import app
from app.services.logistics_service import assess_logistics


def headers(user="U1001", tenant="TENANT-A", role="customer"):
    return {"x-user-id": user, "x-tenant-id": tenant, "x-user-role": role}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_path", str(tmp_path / "logistics.db"))
    monkeypatch.setattr(settings, "mock_mode", True)
    with TestClient(app) as c:
        for user, tenant in (("U1001", "TENANT-A"), ("U1002", "TENANT-A"), ("U2001", "TENANT-B")):
            execute("INSERT INTO customers VALUES (?,?,?,?,?,?,?,?)",
                    (user, tenant, user, "normal", 100, 0, 0, 0))
        for oid, user, tenant, shipment in (
            ("O10001", "U1001", "TENANT-A", "in_transit"),
            ("O10002", "U1001", "TENANT-A", "not_shipped"),
            ("O10003", "U1001", "TENANT-A", "delivered"),
            ("O10004", "U1001", "TENANT-A", "in_transit"),
            ("O10005", "U1001", "TENANT-A", "in_transit"),
            ("O20001", "U2001", "TENANT-B", "in_transit"),
        ):
            execute("INSERT INTO orders VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (oid, tenant, user, 699, "paid", "paid", shipment,
                     "TRACK-" + oid, "electronics", "2026-12-01", None))
        for oid, status, hours in (
            ("O10001", "in_transit", 38), ("O10003", "delivered", 100),
            ("O10005", "in_transit", 23), ("O20001", "in_transit", 40),
        ):
            execute("INSERT INTO logistics VALUES (?,?,?,?,?)",
                    (oid, status, "上海分拨中心", hours, "2026-12-01T12:00:00"))
        yield c


def chat(client, oid="O10001", h=None):
    return client.post("/api/v1/chat", json={"message": f"订单 {oid} 物流两天没更新"}, headers=h or headers())


def lookup(client, oid="O10001", h=None):
    return client.get(f"/api/v1/orders/{oid}/logistics", headers=h or headers())


@pytest.mark.parametrize("hours,classification,reason", [
    (0, "normal", "IN_TRANSIT"), (23, "normal", "IN_TRANSIT"),
    (24, "abnormal", "STALE_LOGISTICS"), (25, "abnormal", "STALE_LOGISTICS"),
    (None, "unknown", "INVALID_UPDATE_HOURS"), (-1, "unknown", "INVALID_UPDATE_HOURS"),
    (24.5, "unknown", "INVALID_UPDATE_HOURS"), ("24", "unknown", "INVALID_UPDATE_HOURS"),
])
def test_stale_threshold(hours, classification, reason):
    result = assess_logistics("in_transit", {"status": "in_transit", "last_update_hours": hours})
    assert result["classification"] == classification
    assert result["reason_code"] == reason
    assert result["threshold_hours"] == 24


def test_read_only_get_reports_stale_without_creating_ticket(client):
    r = lookup(client)
    assert r.status_code == 200
    result = r.json()
    assert result["order_id"] == "O10001"
    assert result["tracking_no"] == "TRACK-O10001"
    assert result["logistics"]["last_update_hours"] == 38
    assert result["assessment"]["reason_code"] == "STALE_LOGISTICS"
    assert "ticket" not in result
    assert fetch_all("SELECT * FROM tickets") == []


@pytest.mark.parametrize("oid,classification,reason", [
    ("O10002", "not_shipped", "NOT_SHIPPED"),
    ("O10003", "delivered", "DELIVERED"),
    ("O10004", "unknown", "MISSING_LOGISTICS"),
    ("O10005", "normal", "IN_TRANSIT"),
])
def test_non_anomalous_chat_does_not_create_ticket(client, oid, classification, reason):
    r = chat(client, oid)
    assert r.status_code == 200
    b = r.json()
    assert b["assessment"]["classification"] == classification
    assert b["assessment"]["reason_code"] == reason
    assert b["ticket"] is None
    assert b["ticket_created"] is False
    assert lookup(client, oid).json()["assessment"] == b["assessment"]
    assert fetch_all("SELECT * FROM tickets") == []


@pytest.mark.parametrize("status", ["exception", "delivery_failed", "lost"])
def test_explicit_carrier_failure_creates_p2_even_without_elapsed_hours(client, status):
    execute("UPDATE logistics SET status=?,last_update_hours=NULL WHERE order_id='O10001'", (status,))
    b = chat(client).json()
    assert b["assessment"]["reason_code"] == "CARRIER_EXCEPTION"
    assert b["ticket_created"] is True
    assert b["ticket"]["priority"] == "P2"


@pytest.mark.parametrize("status,hours,reason", [
    ("unknown", 100, "UNKNOWN_LOGISTICS_STATUS"),
    ("in_transit", None, "INVALID_UPDATE_HOURS"),
    ("in_transit", -1, "INVALID_UPDATE_HOURS"),
    ("in_transit", "bad", "INVALID_UPDATE_HOURS"),
])
def test_invalid_snapshot_is_unknown_not_false_positive(client, status, hours, reason):
    execute("UPDATE logistics SET status=?,last_update_hours=? WHERE order_id='O10001'", (status, hours))
    b = chat(client).json()
    assert b["assessment"]["reason_code"] == reason
    assert b["ticket"] is None
    assert lookup(client).status_code == 200
    assert fetch_all("SELECT * FROM tickets") == []


def test_chat_creates_and_reuses_active_ticket(client):
    first = chat(client).json()
    assert first["mode"] == "direct_tool"
    assert first["intent"] == "logistics_query"
    assert first["ticket_created"] is True
    t = first["ticket"]
    assert t["category"] == "logistics_abnormal"
    assert t["priority"] == "P2"
    assert t["assigned_group"] == "logistics_support"
    assert t["user_id"] == "U1001"
    assert t["source"] == "agent"
    assert t["status"] == "open"
    assert t["sla_due_at"]
    assert "已创建" in first["answer"]
    for status in ("open", "in_progress"):
        execute("UPDATE tickets SET status=? WHERE id=?", (status, t["id"]))
        later = chat(client).json()
        assert later["ticket_created"] is False
        assert later["ticket"]["id"] == t["id"]
        assert "已复用" in later["answer"]
        assert len(fetch_all("SELECT * FROM tickets")) == 1
    execute("UPDATE tickets SET status='resolved' WHERE id=?", (t["id"],))
    later = chat(client).json()
    assert later["ticket_created"] is True
    assert later["ticket"]["id"] != t["id"]


def test_concurrent_chat_creates_only_one_active_ticket(client):
    with ThreadPoolExecutor(max_workers=4) as pool:
        bodies = list(pool.map(lambda _: chat(client).json(), range(4)))
    assert sum(b["ticket_created"] for b in bodies) == 1
    assert len({b["ticket"]["id"] for b in bodies}) == 1
    assert len(fetch_all("SELECT * FROM tickets")) == 1


@pytest.mark.parametrize("role", ["agent", "admin"])
def test_staff_ticket_belongs_to_order_customer(client, role):
    b = chat(client, h=headers(user="STAFF", role=role)).json()
    assert b["ticket"]["user_id"] == "U1001"
    assert b["ticket"]["tenant_id"] == "TENANT-A"
    assert chat(client).json()["ticket_created"] is False


@pytest.mark.parametrize("oid,h,status", [
    ("O10001", headers("U1002"), 403),
    ("O10001", headers(role="viewer"), 403),
    ("O20001", headers(), 404),
    ("O20001", headers(role="agent"), 404),
    ("O99999", headers(), 404),
])
def test_denied_access_never_creates_ticket(client, oid, h, status):
    assert lookup(client, oid, h).status_code == status
    assert chat(client, oid, h).status_code == status
    assert fetch_all("SELECT * FROM tickets") == []


def test_invalid_order_and_missing_order_number(client):
    assert lookup(client, "10001").status_code == 422
    assert client.post("/api/v1/chat", json={"message": "查一下物流"}, headers=headers()).status_code == 400


def test_manual_logistics_ticket_uses_same_priority_and_is_reused(client):
    manual = client.post("/api/v1/tickets", headers=headers(), json={
        "order_id": "O10001", "category": "logistics_abnormal", "description": "物流长时间没有更新"
    })
    assert manual.status_code == 201
    assert manual.json()["ticket"]["priority"] == "P2"
    b = chat(client).json()
    assert b["ticket_created"] is False
    assert b["ticket"]["id"] == manual.json()["ticket"]["id"]


def test_seeded_mock_cases(tmp_path, monkeypatch):
    from app.scripts_seed import seed

    monkeypatch.setattr(settings, "database_path", str(tmp_path / "demo.db"))
    monkeypatch.setattr(settings, "mock_mode", True)
    seed()  # Only the isolated temporary database is reset.
    with TestClient(app) as c:
        cases = c.get("/api/v1/mock-cases").json()
        assert {x["case_key"] for x in cases} >= {
            "logistics_stale", "logistics_not_shipped", "logistics_delivered"
        }
        for key, expected in (
            ("logistics_stale", "abnormal"),
            ("logistics_not_shipped", "not_shipped"),
            ("logistics_delivered", "delivered"),
        ):
            r = c.post("/api/v1/mock-cases/run", json={"case_key": key})
            assert r.status_code == 200
            assert r.json()["assessment"]["classification"] == expected
            assert r.json()["ticket_created"] is (expected == "abnormal")
        assert len(fetch_all("SELECT * FROM tickets WHERE category='logistics_abnormal'")) == 1
