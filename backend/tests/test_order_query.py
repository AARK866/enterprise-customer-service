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
    database_path = tmp_path / "day01_test.db"
    monkeypatch.setattr(settings, "database_path", str(database_path))

    with TestClient(app) as test_client:
        execute(
            """INSERT INTO orders (
                id, tenant_id, user_id, amount, status, payment_status,
                shipment_status, tracking_no, product_type, created_at, delivered_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                "O10001",
                "TENANT-A",
                "U1001",
                699.0,
                "shipped",
                "paid",
                "in_transit",
                "SF10001",
                "electronics",
                "2026-12-01T10:00:00",
                None,
            ),
        )
        yield test_client


def customer_headers(user_id="U1001", tenant_id="TENANT-A"):
    return {
        "x-user-id": user_id,
        "x-tenant-id": tenant_id,
        "x-user-role": "customer",
    }


def test_customer_can_query_own_order(client):
    response = client.get("/api/v1/orders/O10001", headers=customer_headers())

    assert response.status_code == 200
    body = response.json()
    assert body["id"] == "O10001"
    assert body["amount"] == 699.0
    assert body["status"] == "shipped"
    assert body["tracking_no"] == "SF10001"


def test_customer_cannot_query_another_users_order(client):
    response = client.get(
        "/api/v1/orders/O10001",
        headers=customer_headers(user_id="U1002"),
    )

    assert response.status_code == 403
    assert response.json()["detail"] == "ORDER_ACCESS_DENIED"


def test_customer_cannot_query_another_tenants_order(client):
    response = client.get(
        "/api/v1/orders/O10001",
        headers=customer_headers(tenant_id="TENANT-B"),
    )

    assert response.status_code == 404
    assert response.json()["detail"] == "ORDER_NOT_FOUND"


def test_missing_order_returns_404(client):
    response = client.get("/api/v1/orders/O99999", headers=customer_headers())

    assert response.status_code == 404
    assert response.json()["detail"] == "ORDER_NOT_FOUND"


def test_invalid_order_id_returns_422(client):
    response = client.get("/api/v1/orders/not-an-order", headers=customer_headers())

    assert response.status_code == 422


def test_chat_can_extract_order_id_without_space(client):
    response = client.post(
        "/api/v1/chat",
        json={"message": "帮我查询订单O10001的状态和金额"},
        headers=customer_headers(),
    )

    assert response.status_code == 200
    body = response.json()
    assert body["intent"] == "order_query"
    assert body["order"]["id"] == "O10001"
    assert "699.00" in body["answer"]


def test_chat_rejects_blank_message(client):
    response = client.post(
        "/api/v1/chat",
        json={"message": "   "},
        headers=customer_headers(),
    )

    assert response.status_code == 422
