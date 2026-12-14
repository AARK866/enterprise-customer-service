import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import settings
from app.db.database import execute, fetch_all
from app.main import app


@pytest.fixture()
def client(tmp_path, monkeypatch):
    database_path = tmp_path / "day02_test.db"
    monkeypatch.setattr(settings, "database_path", str(database_path))

    with TestClient(app) as test_client:
        execute(
            "INSERT INTO customers VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            ("U1001", "TENANT-A", "李明", "normal", 420, 0, 0, 0),
        )
        execute(
            "INSERT INTO customers VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            ("U1003", "TENANT-A", "赵先生", "vip", 980, 1, 1, 0),
        )
        for order_id, user_id in (("O10001", "U1001"), ("O10003", "U1003")):
            execute(
                """INSERT INTO orders (
                    id, tenant_id, user_id, amount, status, payment_status,
                    shipment_status, tracking_no, product_type, created_at, delivered_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (order_id, "TENANT-A", user_id, 699.0, "paid", "paid", "not_shipped", None, "electronics", "2026-12-01T10:00:00", None),
            )
        yield test_client


def customer_headers(user_id="U1001", tenant_id="TENANT-A", role="customer"):
    return {
        "x-user-id": user_id,
        "x-tenant-id": tenant_id,
        "x-user-role": role,
    }


def payload(**overrides):
    body = {
        "order_id": "O10001",
        "category": "after_sales",
        "description": "商品无法正常使用，请协助处理。",
    }
    body.update(overrides)
    return body


def test_customer_can_create_ticket_for_own_order(client):
    response = client.post("/api/v1/tickets", json=payload(), headers=customer_headers())

    assert response.status_code == 201
    body = response.json()
    assert body["created"] is True
    assert body["ticket"]["user_id"] == "U1001"
    assert body["ticket"]["order_id"] == "O10001"
    assert body["ticket"]["category"] == "after_sales"
    assert body["ticket"]["priority"] == "P3"
    assert body["ticket"]["status"] == "open"
    assert body["ticket"]["assigned_group"] == "customer_service"
    assert body["ticket"]["source"] == "customer"


def test_customer_cannot_create_ticket_for_another_users_order(client):
    response = client.post("/api/v1/tickets", json=payload(), headers=customer_headers(user_id="U1003"))

    assert response.status_code == 403
    assert response.json()["detail"] == "ORDER_ACCESS_DENIED"


def test_customer_cannot_create_ticket_for_another_tenant_order(client):
    response = client.post("/api/v1/tickets", json=payload(), headers=customer_headers(tenant_id="TENANT-B"))

    assert response.status_code == 404
    assert response.json()["detail"] == "ORDER_NOT_FOUND"


def test_invalid_order_id_is_rejected(client):
    response = client.post("/api/v1/tickets", json=payload(order_id="10001"), headers=customer_headers())

    assert response.status_code == 422


def test_blank_or_too_short_description_is_rejected(client):
    for description in ("     ", "问题"):
        response = client.post("/api/v1/tickets", json=payload(description=description), headers=customer_headers())
        assert response.status_code == 422


def test_invalid_category_is_rejected(client):
    response = client.post("/api/v1/tickets", json=payload(category="unknown"), headers=customer_headers())

    assert response.status_code == 422


def test_duplicate_open_ticket_returns_existing_ticket(client):
    first = client.post("/api/v1/tickets", json=payload(), headers=customer_headers())
    second = client.post("/api/v1/tickets", json=payload(description="补充描述：问题仍然存在。"), headers=customer_headers())

    assert first.status_code == 201
    assert second.status_code == 200
    assert second.json()["created"] is False
    assert second.json()["ticket"]["id"] == first.json()["ticket"]["id"]
    assert len(fetch_all("SELECT * FROM tickets")) == 1


def test_vip_complaint_gets_p1_priority(client):
    response = client.post(
        "/api/v1/tickets",
        json=payload(order_id="O10003", category="complaint", description="商品多次出现故障，请尽快处理。"),
        headers=customer_headers(user_id="U1003"),
    )

    assert response.status_code == 201
    ticket = response.json()["ticket"]
    assert ticket["priority"] == "P1"
    assert ticket["assigned_group"] == "complaint_specialist"


def test_ticket_can_be_created_without_order(client):
    response = client.post(
        "/api/v1/tickets",
        json=payload(order_id=None),
        headers=customer_headers(),
    )

    assert response.status_code == 201
    assert response.json()["ticket"]["order_id"] is None


def test_non_customer_role_cannot_use_self_service_endpoint(client):
    response = client.post("/api/v1/tickets", json=payload(), headers=customer_headers(role="agent"))

    assert response.status_code == 403
    assert response.json()["detail"] == "CUSTOMER_ROLE_REQUIRED"
