"""API tests for ticket list/detail visibility and filtering."""

import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import settings
from app.db.database import execute
from app.main import app


@pytest.fixture()
def client(tmp_path, monkeypatch):
    database_path = tmp_path / "day03_test.db"
    monkeypatch.setattr(settings, "database_path", str(database_path))

    with TestClient(app) as test_client:
        for user_id, tenant_id in (
            ("U1001", "TENANT-A"),
            ("U1002", "TENANT-A"),
            ("U2001", "TENANT-B"),
        ):
            execute(
                "INSERT INTO customers VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (user_id, tenant_id, user_id, "normal", 100, 0, 0, 0),
            )

        insert_ticket("T-A-1", "TENANT-A", "U1001", "open", "P1")
        insert_ticket("T-A-2", "TENANT-A", "U1002", "resolved", "P2")
        insert_ticket("T-B-1", "TENANT-B", "U2001", "open", "P1")
        yield test_client


def insert_ticket(ticket_id, tenant_id, user_id, status, priority):
    execute(
        """INSERT INTO tickets (
            id, tenant_id, user_id, order_id, category, priority, status,
            description, assigned_group, sla_due_at, source
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            ticket_id,
            tenant_id,
            user_id,
            None,
            "after_sales",
            priority,
            status,
            f"{ticket_id} test ticket description",
            "customer_service",
            "2026-12-20T12:00:00",
            "customer",
        ),
    )


def headers(user_id="U1001", tenant_id="TENANT-A", role="customer"):
    return {
        "x-user-id": user_id,
        "x-tenant-id": tenant_id,
        "x-user-role": role,
    }


def test_customer_list_only_contains_own_tickets(client):
    response = client.get("/api/v1/tickets", headers=headers())
    assert response.status_code == 200
    assert [ticket["id"] for ticket in response.json()] == ["T-A-1"]


def test_agent_can_list_all_tickets_inside_own_tenant(client):
    response = client.get("/api/v1/tickets", headers=headers(role="agent"))
    assert response.status_code == 200
    assert {ticket["id"] for ticket in response.json()} == {"T-A-1", "T-A-2"}


def test_agent_cannot_list_another_tenant_tickets(client):
    response = client.get(
        "/api/v1/tickets", headers=headers(tenant_id="TENANT-B", role="agent")
    )
    assert response.status_code == 200
    assert [ticket["id"] for ticket in response.json()] == ["T-B-1"]


def test_customer_can_read_own_ticket_detail(client):
    response = client.get("/api/v1/tickets/T-A-1", headers=headers())
    assert response.status_code == 200
    assert response.json()["id"] == "T-A-1"
    assert response.json()["description"] == "T-A-1 test ticket description"


def test_customer_cannot_read_another_customers_ticket(client):
    response = client.get("/api/v1/tickets/T-A-2", headers=headers())
    assert response.status_code == 403
    assert response.json()["detail"] == "TICKET_ACCESS_DENIED"


def test_customer_cannot_read_another_tenants_ticket(client):
    response = client.get("/api/v1/tickets/T-B-1", headers=headers())
    assert response.status_code == 404
    assert response.json()["detail"] == "TICKET_NOT_FOUND"


def test_agent_can_read_ticket_detail_inside_own_tenant(client):
    response = client.get("/api/v1/tickets/T-A-2", headers=headers(role="agent"))
    assert response.status_code == 200
    assert response.json()["user_id"] == "U1002"


def test_ticket_list_supports_status_and_priority_filters(client):
    response = client.get(
        "/api/v1/tickets?status=open&priority=P1", headers=headers(role="agent")
    )
    assert response.status_code == 200
    assert [ticket["id"] for ticket in response.json()] == ["T-A-1"]


def test_ticket_list_supports_limit_and_offset(client):
    response = client.get(
        "/api/v1/tickets?limit=1&offset=1", headers=headers(role="agent")
    )
    assert response.status_code == 200
    assert len(response.json()) == 1
    assert response.json()[0]["id"] == "T-A-1"


def test_unsupported_role_cannot_query_tickets(client):
    response = client.get("/api/v1/tickets", headers=headers(role="guest"))
    assert response.status_code == 403
    assert response.json()["detail"] == "TICKET_ROLE_NOT_ALLOWED"


def test_invalid_priority_filter_is_rejected(client):
    response = client.get("/api/v1/tickets?priority=urgent", headers=headers())
    assert response.status_code == 422
