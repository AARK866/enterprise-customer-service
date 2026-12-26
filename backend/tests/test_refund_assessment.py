"""Day 06: isolated seeded databases; both LangGraph and fallback paths."""
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import settings
from app.core.security import SecurityContext
from app.db.database import execute, fetch_all, fetch_one
from app.main import app
from app.scripts_seed import seed
from app.services.refund_service import submit_checked_refund
from app.services.rules import refund_eligibility, refund_risk, refund_decision, approval_chain
from app.services.tasking import get_task, create_task, claim_next_task
from app.worker import run_once
from app.workflow import service_graph


def h(user="U1002", role="customer", tenant="TENANT-DEMO"):
    return {"x-user-id": user, "x-user-role": role, "x-tenant-id": tenant}


STAFF = h("support-agent", "agent")


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_path", str(tmp_path / "refund.db"))
    monkeypatch.setattr(settings, "mock_mode", True)
    seed()
    with TestClient(app) as c:
        yield c


@pytest.fixture(params=["graph", "fallback"])
def engine(request, monkeypatch):
    if request.param == "graph" and service_graph.GRAPH is None:
        pytest.skip("LangGraph not installed")
    if request.param == "fallback":
        monkeypatch.setattr(service_graph, "GRAPH", None)
    return request.param


def assess(c, oid="O10002", headers=None):
    return c.get(f"/api/v1/orders/{oid}/refund-assessment", headers=headers or h())


def start(c, oid="O10002", headers=None):
    r = c.post("/api/v1/chat", json={"message": f"订单 {oid} 帮我退款"}, headers=headers or h())
    assert r.status_code == 200, r.text
    return r.json()["task_id"]


def run(task_id):
    assert run_once()
    result = get_task(task_id)
    assert result["status"] != "failed", result
    return result


def approvals(task_id):
    return fetch_all("SELECT * FROM approval_records WHERE task_id=? ORDER BY sequence_no", (task_id,))


def decide(c, row, status="approved", headers=None):
    # Day 10 deliberately separates the two reviewer roles; ordinary staff is read-only.
    role = row["approver_role"]
    actor = h(f"{role}-demo", role)
    return c.post(f"/api/v1/approvals/{row['id']}/decision",
                  json={"status": status, "comment": "测试审批意见"}, headers=headers or actor)


def submitted(oid="O10002"):
    return fetch_all("SELECT * FROM refund_requests WHERE order_id=?", (oid,))


@pytest.mark.parametrize("overrides,history,reason", [
    ({}, [], "PAID_NOT_SHIPPED_FULL_REFUND"),
    ({"payment_status": "unpaid"}, [], "ORDER_NOT_PAID"),
    ({"payment_status": None}, [], "ORDER_NOT_PAID"),
    ({"shipment_status": "in_transit"}, [], "RETURN_FLOW_REQUIRED"),
    ({"shipment_status": "delivered"}, [], "RETURN_FLOW_REQUIRED"),
    ({"shipment_status": None}, [], "RETURN_FLOW_REQUIRED"),
    ({"status": "cancelled"}, [], "ORDER_STATUS_NOT_REFUNDABLE"),
    ({"status": "refund_processing"}, [], "ORDER_STATUS_NOT_REFUNDABLE"),
    ({"amount": 0}, [], "INVALID_REFUND_AMOUNT"),
    ({"amount": -100}, [], "INVALID_REFUND_AMOUNT"),
    ({"amount": None}, [], "INVALID_REFUND_AMOUNT"),
    ({"amount": "invalid"}, [], "INVALID_REFUND_AMOUNT"),
    ({"amount": float("inf")}, [], "INVALID_REFUND_AMOUNT"),
    ({}, [{"id": "old"}], "DUPLICATE_REFUND_REQUEST"),
])
def test_eligibility(overrides, history, reason):
    order = {"payment_status": "paid", "shipment_status": "not_shipped", "status": "paid", "amount": 399}
    result = refund_eligibility({**order, **overrides}, history)
    assert result["reason"] == reason
    assert result["eligible"] is (reason == "PAID_NOT_SHIPPED_FULL_REFUND")
    assert result["message"]


@pytest.mark.parametrize("amount,vip,count,age,score,level", [
    (4999.99,"normal",0,30,0,"low"),
    (5000,"normal",0,30,60,"high"),
    (9999.99,"vip",0,30,60,"high"),
    (10000,"vip",0,30,80,"high"),
    (399,"normal",1,30,0,"low"),
    (399,"normal",2,30,30,"medium"),
    (399,"normal",0,29,30,"medium"),
    (399,"normal",2,29,60,"high"),
    (12999,"vip",2,1,100,"high"),
    (399,"normal",None,30,30,"medium"),
    (399,"normal",0,-1,30,"medium"),
])
def test_risk_boundaries(amount,vip,count,age,score,level):
    risk = refund_risk({"amount":amount},{"vip_level":vip,"recent_refund_count":count,"account_age_days":age},{"eligible":True})
    assert risk["score"] == score
    assert risk["risk_level"] == level
    assert len(approval_chain(risk)) == {"low":0,"medium":1,"high":2}[level]


def test_read_only_assessment_and_scope(client):
    before = {t:fetch_all(f"SELECT * FROM {t}") for t in ("tasks","refund_requests","tickets","approval_records")}
    low = assess(client).json()
    assert low["decision"] == "auto_refund"
    assert low["amount"] == 399
    assert low["policy_version"] == "day06-v1"
    high = assess(client,"O10003",h("U1003")).json()
    assert high["risk"]["score"] == 80 and len(high["approval_chain"]) == 2
    duplicate = assess(client,"O10004",h("U1004")).json()
    assert duplicate["decision"] == "duplicate_blocked"
    assert duplicate["approval_chain"] == []
    assert assess(client,"O10002",h("U1001")).status_code == 403
    assert assess(client,"O10002",h("U1002",tenant="OTHER")).status_code == 404
    assert assess(client,"O10002",h(role="viewer")).status_code == 403
    assert assess(client,"bad").status_code == 422
    assert assess(client,"O10002",STAFF).json() == low
    assert {t:fetch_all(f"SELECT * FROM {t}") for t in before} == before


def test_refund_chat_rejects_unauthorized_before_queue(client):
    for headers,status in ((h("U1001"),403),(h(tenant="OTHER"),404),(STAFF,403)):
        r=client.post("/api/v1/chat",json={"message":"订单 O10002 帮我退款"},headers=headers)
        assert r.status_code == status
    assert fetch_all("SELECT * FROM tasks") == []


def test_low_risk_and_repeat(client, engine):
    tid=start(client)
    r=run(tid)["result"]
    assert r["outcome"] == "refund_submitted" and r["refund"]["amount"] == 399
    assert r["risk"]["risk_level"] == "low"
    assert len(submitted()) == 1
    assert fetch_one("SELECT status FROM orders WHERE id='O10002'")["status"] == "refund_processing"
    assert not approvals(tid)
    second=run(start(client))["result"]
    assert second["outcome"] == "duplicate_blocked" and second["refund"] is None
    assert second["ticket"]["category"] == "refund_duplicate"
    assert len(submitted()) == 1


def test_medium_single_approval(client, engine):
    execute("UPDATE customers SET recent_refund_count=2 WHERE id='U1002'")
    tid=start(client)
    result=run(tid)
    assert result["status"] == "waiting_approval"
    assert result["result"]["risk"]["risk_level"] == "medium"
    rows=approvals(tid)
    assert [a["approver_role"] for a in rows] == ["refund_specialist"]
    assert submitted() == []
    assert decide(client,rows[0]).status_code == 200
    assert run(tid)["result"]["outcome"] == "refund_submitted"
    assert len(submitted()) == 1


def test_high_two_approval_gate(client, engine):
    tid=start(client,"O10003",h("U1003"))
    assert run(tid)["status"] == "waiting_approval"
    rows=approvals(tid)
    assert [a["approver_role"] for a in rows] == ["refund_specialist","service_manager"]
    assert decide(client,rows[1]).status_code == 409
    assert decide(client,rows[0],headers=h("U1003")).status_code == 403
    assert decide(client,rows[0],headers=h("support","agent","OTHER")).status_code == 404
    assert decide(client,rows[0]).status_code == 200
    assert get_task(tid)["status"] == "waiting_approval"
    assert decide(client,rows[0],"rejected").status_code == 409
    assert submitted("O10003") == []
    assert decide(client,rows[1]).status_code == 200
    assert get_task(tid)["status"] == "resume_pending"
    assert run(tid)["result"]["outcome"] == "refund_submitted"
    assert len(submitted("O10003")) == 1
    assert decide(client,rows[1]).status_code == 409


@pytest.mark.parametrize("status,shipment,payment", [
    ("paid","in_transit","paid"), ("paid","not_shipped","unpaid"), ("cancelled","not_shipped","paid"),
])
def test_high_amount_ineligible_never_creates_executable_approval(client, engine,status,shipment,payment):
    execute("UPDATE orders SET status=?,shipment_status=?,payment_status=? WHERE id='O10003'",(status,shipment,payment))
    tid=start(client,"O10003",h("U1003"))
    r=run(tid)["result"]
    assert r["outcome"] == "manual_review"
    assert r["ticket"]["category"] == "refund_review"
    assert r["risk"]["risk_level"] == "high"
    assert not approvals(tid)
    assert submitted("O10003") == []


def test_rejection_does_not_refund(client, engine):
    tid=start(client,"O10003",h("U1003"))
    run(tid)
    rows=approvals(tid)
    assert decide(client,rows[0],"rejected").status_code == 200
    assert [x["status"] for x in approvals(tid)] == ["rejected","cancelled"]
    assert run(tid)["result"]["outcome"] == "approval_rejected"
    assert submitted("O10003") == []


@pytest.mark.parametrize("change", ["shipment","amount","risk","duplicate"])
def test_recheck_after_approval_blocks_changed_state(client,engine,change):
    execute("UPDATE customers SET recent_refund_count=2 WHERE id='U1002'")
    tid=start(client)
    run(tid)
    assert decide(client,approvals(tid)[0]).status_code == 200
    if change=="shipment":
        execute("UPDATE orders SET shipment_status='in_transit' WHERE id='O10002'")
    elif change=="amount":
        execute("UPDATE orders SET amount=400 WHERE id='O10002'")
    elif change=="risk":
        execute("UPDATE customers SET account_age_days=1 WHERE id='U1002'")
    else:
        execute("INSERT INTO refund_requests(id,tenant_id,user_id,order_id,idempotency_key,amount,status) VALUES(?,?,?,?,?,?,?)",
                ("old","TENANT-DEMO","U1002","O10002","refund:TENANT-DEMO:O10002",399,"accepted"))
    r=run(tid)["result"]
    assert r["outcome"] == ("duplicate_blocked" if change=="duplicate" else "manual_review")
    assert len(submitted()) == (1 if change=="duplicate" else 0)


def test_atomic_concurrent_submit(client):
    context=SecurityContext("U1002","TENANT-DEMO","customer")
    with ThreadPoolExecutor(max_workers=4) as pool:
        results=list(pool.map(lambda _:submit_checked_refund(context,"O10002","test"),range(4)))
    assert sum(refund is not None for _,refund in results) == 1
    assert len(submitted()) == 1
    assert sum(a["decision"] == "duplicate_blocked" for a,_ in results) == 3


def test_task_claim_is_atomic(client):
    tid=create_task(SecurityContext("U1002","TENANT-DEMO","customer"),"refund",{"order_id":"O10002"})["task_id"]
    with ThreadPoolExecutor(max_workers=3) as pool:
        results=list(pool.map(lambda _:claim_next_task(),range(3)))
    assert [r["id"] for r in results if r] == [tid]


def test_old_approval_without_assessment_cannot_submit(client,engine):
    tid=start(client,"O10003",h("U1003"))
    run(tid)
    for row in approvals(tid):
        assert decide(client,row).status_code == 200
    execute("UPDATE tasks SET result_json='{}' WHERE id=?",(tid,))
    assert run(tid)["result"]["outcome"] == "manual_review"
    assert submitted("O10003") == []


def test_lists_are_tenant_scoped(client,engine):
    tid=start(client,"O10003",h("U1003"))
    run(tid)
    assert client.get("/api/v1/approvals",headers=h()).status_code == 403
    assert len(client.get("/api/v1/approvals",headers=STAFF).json()) == 2
    assert client.get("/api/v1/approvals",headers=h("support","agent","OTHER")).json() == []
    assert client.get("/api/v1/refunds",headers=h()).json() == []
    assert len(client.get("/api/v1/refunds",headers=h("U1004")).json()) == 1
    assert len(client.get("/api/v1/refunds",headers=STAFF).json()) == 1
    assert client.get("/api/v1/refunds",headers=h("support","agent","OTHER")).json() == []


def test_complaint_still_creates_ticket(client,engine):
    resp=client.post("/api/v1/chat",json={"message":"订单 O10005 我要投诉"},headers=h("U1005"))
    assert resp.status_code == 200
    r=run(resp.json()["task_id"])["result"]
    assert r["ticket"]["category"] == "complaint"
    assert r["ticket"]["priority"] == "P1"
