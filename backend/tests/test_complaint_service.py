"""Day 08: deterministic triage, mixed intent, escalations and rollback."""
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import settings
from app.core.security import SecurityContext
from app.db.database import execute, fetch_all, fetch_one, loads
from app.main import app
from app.scripts_seed import seed
from app.services.complaint_service import evaluate_complaint, create_or_escalate_complaint
from app.services.router import route_intent
from app.services.tasking import get_task
from app.worker import run_once
from app.workflow import service_graph


def headers(user="U1002", role="customer", tenant="TENANT-DEMO"):
    return {"x-user-id": user, "x-user-role": role, "x-tenant-id": tenant}


STAFF = headers("agent-demo", "agent")


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_path", str(tmp_path / "complaint.db"))
    monkeypatch.setattr(settings, "mock_mode", True)
    seed()
    with TestClient(app) as c:
        yield c


def preview(c, text="我要投诉", order="O10002", h=None):
    return c.post(f"/api/v1/orders/{order}/complaint-assessment", json={"message":text},headers=h or headers())


def chat(c, message="订单 O10002 我要投诉",h=None):
    return c.post("/api/v1/chat",json={"message":message},headers=h or headers())


def task(c, message="订单 O10002 我要投诉",h=None):
    r=chat(c,message,h)
    assert r.status_code==200,r.text
    assert run_once()
    result=get_task(r.json()["task_id"])
    assert result["status"]=="completed",result
    return result["result"]


def manual(c,tid,old,target,reason="客服核实需加急",h=None):
    return c.patch(f"/api/v1/tickets/{tid}/priority",
                   json={"expected_priority":old,"priority":target,"reason":reason},headers=h or STAFF)


def complaint_rows():
    return fetch_all("SELECT * FROM tickets WHERE category='complaint'")


def events():
    return fetch_all("SELECT * FROM audit_logs WHERE action='complaint_ticket_escalated' ORDER BY id")


@pytest.mark.parametrize("text,expected",[
    ("订单 O10002 我要投诉，帮我退款","complaint"),
    ("订单 O10002 商品冒烟，帮我退款","complaint"),
    ("订单 O10002 我不投诉，只要退款","refund"),
    ("订单 O10002 退款金额不对","refund"),
    ("订单 O10002 服务太差","complaint"),
    ("订单 O10002 物流到哪了","logistics_query"),
    ("订单 O10002 找主管","complaint"),
    ("订单 O10002 没有冒烟，查询状态","order_query"),
])
def test_intent_priority(text,expected):
    assert route_intent(text)["intent"]==expected


@pytest.mark.parametrize("message,vip,history,logistics,score,priority",[
    ("我要投诉","normal",0,None,0,"P3"),
    ("服务太差","normal",0,None,30,"P2"),
    ("我要投诉","normal",2,None,30,"P2"),
    ("服务太差","normal",2,None,60,"P1"),
    ("我要投诉","vip",0,None,60,"P1"),
    ("我要投诉","normal",0,{"classification":"abnormal"},20,"P2"),
    ("我要投诉","normal",None,{"classification":"unknown"},0,"P3"),
    ("商品冒烟","normal",0,None,100,"P0"),
    ("商品没有冒烟","normal",0,None,0,"P3"),
    ("举报，商品起火","vip",3,{"classification":"abnormal"},100,"P0"),
])
def test_risk_rules(message,vip,history,logistics,score,priority):
    a=evaluate_complaint(message,{"vip_level":vip,"complaint_count_30d":history},logistics)
    assert a["score"]==score and a["recommended_priority"]==priority
    assert a["sla_minutes"]=={"P0":15,"P1":30,"P2":120,"P3":480}[priority]


def test_preview_authorization_and_no_side_effect(client):
    assert preview(client).json()["recommended_priority"]=="P3"
    a=preview(client,"物流太差，我要投诉","O10001",headers("U1001")).json()
    assert "VERIFIED_LOGISTICS_ANOMALY" in a["reasons"]
    assert preview(client,order="O10002",h=headers("U1001")).status_code==403
    assert preview(client,h=headers(tenant="OTHER")).status_code==404
    assert preview(client,h=STAFF).status_code==200
    assert not complaint_rows()
    assert not fetch_all("SELECT * FROM tasks")
    assert not fetch_all("SELECT * FROM audit_logs")


@pytest.mark.parametrize("engine",["graph","fallback"])
def test_workflow_create_reuse_escalate_and_no_downgrade(client,monkeypatch,engine):
    if engine=="graph" and service_graph.GRAPH is None: pytest.skip("LangGraph not installed")
    if engine=="fallback": monkeypatch.setattr(service_graph,"GRAPH",None)
    first=task(client)
    tid=first["ticket"]["id"]
    assert first["complaint_action"]=="created"
    assert first["ticket"]["priority"]=="P3"
    assert task(client)["complaint_action"]=="reused"
    second=task(client,"订单 O10002 服务太差，再不解决我要投诉")
    assert second["complaint_action"]=="escalated" and second["ticket"]["id"]==tid
    assert second["ticket"]["priority"]=="P2"
    assert second["ticket"]["sla_due_at"]<=first["ticket"]["sla_due_at"]
    third=task(client,"订单 O10002 商品冒烟，我要投诉并退款")
    assert third["ticket"]["priority"]=="P0"
    assert third["complaint_action"]=="escalated"
    assert task(client)["ticket"]["priority"]=="P0"
    assert len(complaint_rows())==1
    assert len(events())==2
    assert not fetch_all("SELECT * FROM refund_requests WHERE order_id='O10002'")
    assert fetch_all("SELECT * FROM trace_steps WHERE node='complaint_risk'")


def test_chat_rejects_unauthorized_before_queue(client):
    assert chat(client,h=headers("U1001")).status_code==403
    assert chat(client,h=headers(tenant="OTHER")).status_code==404
    assert chat(client,h=STAFF).status_code==403
    assert not fetch_all("SELECT * FROM tasks")


def test_customer_ticket_and_workflow_share_escalation(client):
    path="/api/v1/tickets"
    body={"category":"complaint","order_id":"O10002","description":"订单服务需要投诉处理"}
    r=client.post(path,json=body,headers=headers())
    assert r.status_code==201
    tid=r.json()["ticket"]["id"]
    r=client.post(path,json={**body,"description":"商品冒烟，立即投诉"},headers=headers())
    assert r.status_code==200 and not r.json()["created"]
    assert r.json()["ticket"]["id"]==tid and r.json()["ticket"]["priority"]=="P0"
    assert task(client)["ticket"]["id"]==tid
    assert len(complaint_rows())==1


def test_unlinked_customer_complaint_supported(client):
    r=client.post("/api/v1/tickets",json={"category":"complaint","description":"服务态度太差，需要投诉"},headers=headers())
    assert r.status_code==201 and r.json()["ticket"]["order_id"] is None
    assert r.json()["ticket"]["priority"]=="P2"


def test_manual_escalation_permissions_replay_and_sla(client):
    tid=task(client)["ticket"]["id"]
    early=(datetime.now()-timedelta(minutes=5)).isoformat(timespec="seconds")
    execute("UPDATE tickets SET sla_due_at=? WHERE id=?",(early,tid))
    assert manual(client,tid,"P3","P1",h=headers()).status_code==403
    assert manual(client,tid,"P3","P1",h=headers("staff","agent","OTHER")).status_code==404
    r=manual(client,tid,"P3","P1").json()
    assert r["changed"] and r["ticket"]["priority"]=="P1"
    assert r["ticket"]["sla_due_at"]==early
    assert manual(client,tid,"P3","P1").json()["changed"] is False
    assert manual(client,tid,"P1","P2").status_code==409
    assert manual(client,tid,"P3","P0").status_code==409
    assert manual(client,tid,"P1","P0",reason=" ").status_code==422
    assert len(events())==1
    assert loads(events()[0]["detail_json"])["from_priority"]=="P3"


def test_closed_complaint_can_create_new_ticket_but_not_escalate_old(client):
    first=task(client)["ticket"]
    execute("UPDATE tickets SET status='closed' WHERE id=?",(first["id"],))
    assert manual(client,first["id"],"P3","P1").status_code==409
    second=task(client)["ticket"]
    assert second["id"]!=first["id"]
    assert len(complaint_rows())==2


def test_noncomplaint_cannot_escalate(client):
    r=client.post("/api/v1/tickets",json={"category":"after_sales","order_id":"O10002","description":"售后问题需要协助"},headers=headers())
    assert manual(client,r.json()["ticket"]["id"],"P3","P1").status_code==409


def test_concurrent_complaint_creation_and_escalation(client):
    ctx=SecurityContext("U1002","TENANT-DEMO","customer")
    with ThreadPoolExecutor(max_workers=4) as pool:
        results=list(pool.map(lambda _:create_or_escalate_complaint(ctx,"O10002","我要投诉"),range(4)))
    assert len({r["ticket"]["id"] for r in results})==1
    assert sum(r["action"]=="created" for r in results)==1
    with ThreadPoolExecutor(max_workers=4) as pool:
        results=list(pool.map(lambda _:create_or_escalate_complaint(ctx,"O10002","商品冒烟，我要投诉"),range(4)))
    assert sum(r["action"]=="escalated" for r in results)==1
    assert len(events())==1
    assert complaint_rows()[0]["priority"]=="P0"


def test_audit_failure_rolls_back_escalation(client):
    tid=task(client)["ticket"]["id"]
    before=fetch_one("SELECT * FROM tickets WHERE id=?",(tid,))
    execute("""CREATE TRIGGER reject_complaint_audit BEFORE INSERT ON audit_logs
               WHEN NEW.action='complaint_ticket_escalated'
               BEGIN SELECT RAISE(ABORT,'audit failure'); END""")
    with pytest.raises(Exception,match="audit failure"):
        manual(client,tid,"P3","P1")
    after=fetch_one("SELECT * FROM tickets WHERE id=?",(tid,))
    assert after==before and not events()
