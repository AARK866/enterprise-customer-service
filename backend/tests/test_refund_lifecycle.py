"""Day 07: request replay, lifecycle, atomic state and legacy DB compatibility."""
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import settings
from app.core.security import SecurityContext
from app.db.database import execute, fetch_one, fetch_all, loads
from app.db.schema import init_schema
from app.main import app
from app.scripts_seed import seed
from app.services.refund_service import submit_checked_refund
from app.worker import run_once
from app.workflow import service_graph


def headers(user="U1002", role="customer", tenant="TENANT-DEMO"):
    return {"x-user-id": user, "x-user-role": role, "x-tenant-id": tenant}


STAFF = headers("support-agent", "agent")


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_path", str(tmp_path / "day07.db"))
    monkeypatch.setattr(settings, "mock_mode", True)
    seed()
    with TestClient(app) as c:
        yield c


def chat(c, key=None, text="订单 O10002 帮我退款", h=None):
    h = dict(h or headers())
    if key is not None:
        h["Idempotency-Key"] = key
    return c.post("/api/v1/chat", json={"message": text}, headers=h)


def refund():
    return fetch_one("SELECT * FROM refund_requests WHERE order_id='O10002'")


def order(oid="O10002"):
    return fetch_one("SELECT * FROM orders WHERE id=?", (oid,))


def accepted():
    assessment, r = submit_checked_refund(SecurityContext("U1002","TENANT-DEMO","customer"),"O10002","test")
    assert assessment["decision"] == "auto_refund" and r["status"] == "accepted"
    return r


def advance(c, rid, before, after, comment="", h=None):
    return c.patch(f"/api/v1/refunds/{rid}/status",
                   json={"expected_status":before,"status":after,"comment":comment},headers=h or STAFF)


def audits():
    return fetch_all("SELECT * FROM audit_logs WHERE action='refund_status_changed' ORDER BY id")


def test_same_key_replays_same_task_before_and_after_execution(client):
    first=chat(client,"request-001").json()
    second=chat(client,"request-001").json()
    assert first["idempotent_reuse"] is False and second["idempotent_reuse"] is True
    assert first["task_id"] == second["task_id"]
    assert first["trace_id"] == second["trace_id"]
    assert len(fetch_all("SELECT * FROM tasks")) == 1
    assert len(fetch_all("SELECT * FROM task_events WHERE event_type='task_created'")) == 1
    assert run_once()
    third=chat(client,"request-001").json()
    assert third["idempotent_reuse"] and third["status"] == "completed"
    assert third["task_id"] == first["task_id"]
    assert len(fetch_all("SELECT * FROM refund_requests WHERE order_id='O10002'")) == 1
    assert len(fetch_all("SELECT * FROM audit_logs WHERE action='refund_mock_submitted'")) == 1


def test_same_key_changed_request_conflicts(client):
    assert chat(client,"same").status_code == 200
    r=chat(client,"same","请退款订单 O10002，原因有变化")
    assert r.status_code == 409
    assert r.json()["detail"] == "IDEMPOTENCY_KEY_CONFLICT"
    assert len(fetch_all("SELECT * FROM tasks")) == 1


def test_key_scoped_to_customer_and_tenant(client):
    a=chat(client,"same").json()
    b=chat(client,"same","订单 O10003 帮我退款",headers("U1003")).json()
    assert a["task_id"] != b["task_id"]
    assert chat(client,"same","订单 O10002 帮我退款",headers("U1003")).status_code == 403
    assert chat(client,"same",h=headers(tenant="OTHER")).status_code == 404
    execute("INSERT INTO customers SELECT 'U2002','OTHER',user_name,vip_level,account_age_days,recent_ticket_count,recent_refund_count,complaint_count_30d FROM customers WHERE id='U1002'")
    execute("INSERT INTO orders SELECT 'O20002','OTHER','U2002',amount,status,payment_status,shipment_status,tracking_no,product_type,created_at,delivered_at FROM orders WHERE id='O10002'")
    c=chat(client,"same","订单 O20002 帮我退款",headers("U2002",tenant="OTHER")).json()
    assert len({a["task_id"],b["task_id"],c["task_id"]}) == 3


@pytest.mark.parametrize("key",["","bad key","a"*129])
def test_invalid_request_key(client,key):
    assert chat(client,key).status_code == 422
    assert not fetch_all("SELECT * FROM tasks")


def test_concurrent_replay_only_creates_one_task(client):
    with ThreadPoolExecutor(max_workers=5) as pool:
        results=list(pool.map(lambda _:chat(client,"parallel").json(),range(5)))
    assert len({r["task_id"] for r in results}) == 1
    assert sum(not r["idempotent_reuse"] for r in results) == 1
    assert len(fetch_all("SELECT * FROM refund_task_keys")) == 1
    assert len(fetch_all("SELECT * FROM task_events WHERE event_type='task_created'")) == 1


def test_distinct_keys_same_order_keep_business_dedup(client):
    first=chat(client,"a").json()
    second=chat(client,"b").json()
    assert first["task_id"] != second["task_id"]
    assert run_once() and run_once()
    outcomes={loads(r["result_json"])["outcome"] for r in fetch_all("SELECT * FROM tasks")}
    assert outcomes == {"refund_submitted","duplicate_blocked"}
    assert len(fetch_all("SELECT * FROM refund_requests WHERE order_id='O10002'")) == 1


def test_waiting_approval_replay_does_not_duplicate_chain(client):
    first=chat(client,"high","订单 O10003 帮我退款",headers("U1003")).json()
    assert run_once()
    retry=chat(client,"high","订单 O10003 帮我退款",headers("U1003")).json()
    assert retry["status"] == "waiting_approval" and retry["task_id"] == first["task_id"]
    assert len(fetch_all("SELECT * FROM approval_records")) == 2


def test_no_key_retains_old_contract(client):
    assert chat(client).json()["status"] == "pending"
    assert chat(client).json()["status"] == "pending"
    assert len(fetch_all("SELECT * FROM tasks")) == 2
    assert not fetch_all("SELECT * FROM refund_task_keys")


def test_refund_status_success_and_replay(client):
    rid=accepted()["id"]
    assert order()["status"] == "refund_processing"
    assert client.get("/api/v1/dashboard").json()["refund_total"] == 0
    r=advance(client,rid,"accepted","processing").json()
    assert r["changed"] and r["refund"]["status"] == "processing"
    assert advance(client,rid,"accepted","processing").json()["changed"] is False
    r=advance(client,rid,"processing","succeeded").json()
    assert r["changed"] and r["refund"]["status"] == "succeeded"
    assert advance(client,rid,"processing","succeeded").json()["changed"] is False
    assert len(audits()) == 2
    assert order()["status"] == "refunded" and order()["payment_status"] == "refunded"
    assert client.get("/api/v1/dashboard").json()["refund_total"] == 399
    assert client.get(f"/api/v1/refunds/{rid}",headers=headers()).json()["status"] == "succeeded"
    assert client.get("/api/v1/refunds",headers=STAFF,params={"status":"succeeded"}).json()[0]["id"] == rid


def test_failed_refund_does_not_mark_payment_refunded_or_release_dedupe(client):
    rid=accepted()["id"]
    assert advance(client,rid,"accepted","processing").status_code == 200
    assert advance(client,rid,"processing","failed").status_code == 409
    assert advance(client,rid,"processing","failed","模拟渠道超时").status_code == 200
    assert order()["status"] == "refund_failed" and order()["payment_status"] == "paid"
    assert loads(audits()[-1]["detail_json"])["comment"] == "模拟渠道超时"
    assert client.get("/api/v1/dashboard").json()["refund_total"] == 0
    a,r=submit_checked_refund(SecurityContext("U1002","TENANT-DEMO","customer"),"O10002","retry")
    assert a["decision"] == "duplicate_blocked" and r is None


@pytest.mark.parametrize("before,after",[
    ("accepted","succeeded"),("accepted","failed"),("processing","succeeded"),("succeeded","processing"),("accepted","accepted")
])
def test_disallowed_or_stale_transition(client,before,after):
    rid=accepted()["id"]
    assert advance(client,rid,before,after,"test").status_code == 409
    assert refund()["status"] == "accepted"
    assert not audits()


def test_refund_access_scope_and_invalid_status(client):
    rid=accepted()["id"]
    assert client.get(f"/api/v1/refunds/{rid}",headers=headers()).status_code == 200
    assert client.get(f"/api/v1/refunds/{rid}",headers=headers("U1001")).status_code == 403
    assert client.get(f"/api/v1/refunds/{rid}",headers=headers(tenant="OTHER")).status_code == 404
    assert advance(client,rid,"accepted","processing",h=headers()).status_code == 403
    assert advance(client,rid,"accepted","processing",h=headers("staff","agent","OTHER")).status_code == 404
    assert advance(client,rid,"accepted","invalid").status_code == 422
    assert client.get("/api/v1/refunds",params={"status":"invalid"},headers=STAFF).status_code == 422


def test_legacy_seed_accepted_can_be_processed(client):
    rid="RR-HISTORY-10004"
    assert order("O10004")["status"] == "paid"
    assert advance(client,rid,"accepted","processing").status_code == 200
    assert order("O10004")["status"] == "refund_processing"
    assert advance(client,rid,"processing","succeeded").status_code == 200
    assert order("O10004")["status"] == "refunded"


@pytest.mark.parametrize("field,value",[("shipment_status","in_transit"),("amount",400),("status","cancelled"),("payment_status","unpaid")])
def test_changed_order_blocks_success(client,field,value):
    rid=accepted()["id"]
    assert advance(client,rid,"accepted","processing").status_code == 200
    execute(f"UPDATE orders SET {field}=? WHERE id='O10002'",(value,))
    assert advance(client,rid,"processing","succeeded").status_code == 409
    assert refund()["status"] == "processing"
    assert len(audits()) == 1


def test_status_audit_failure_rolls_back_both_rows(client):
    rid=accepted()["id"]
    advance(client,rid,"accepted","processing")
    execute("""CREATE TRIGGER reject_refund_audit BEFORE INSERT ON audit_logs
               WHEN NEW.action='refund_status_changed'
               BEGIN SELECT RAISE(ABORT,'audit failure'); END""")
    with pytest.raises(Exception,match="audit failure"):
        advance(client,rid,"processing","succeeded")
    assert refund()["status"] == "processing"
    assert order()["status"] == "refund_processing" and order()["payment_status"] == "paid"
    assert len(audits()) == 1


def test_concurrent_final_transitions_only_one_wins(client):
    rid=accepted()["id"]
    advance(client,rid,"accepted","processing")
    with ThreadPoolExecutor(max_workers=2) as pool:
        results=list(pool.map(lambda s:advance(client,rid,"processing",s,"test"),["succeeded","failed"]))
    assert sorted(r.status_code for r in results) == [200,409]
    assert len(audits()) == 2
    assert order()["payment_status"] == ("refunded" if refund()["status"]=="succeeded" else "paid")


def test_schema_upgrade_preserves_existing_refunds_and_tasks(client):
    assert chat(client).status_code == 200
    before=fetch_all("SELECT * FROM refund_requests")
    execute("DROP TABLE refund_task_keys")
    init_schema()
    init_schema()
    assert fetch_all("SELECT * FROM refund_requests") == before
    assert len(fetch_all("SELECT * FROM tasks")) == 1
    assert chat(client,"post-upgrade").status_code == 200
    assert len(fetch_all("SELECT * FROM refund_task_keys")) == 1
    seed()
    assert fetch_all("SELECT * FROM refund_task_keys") == []
