"""Day 10: distinct reviewers, safe state transitions and task visibility."""
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.db.database import connect, execute, fetch_all, fetch_one, loads
from app.db.schema import init_schema
from app.main import app
from app.scripts_seed import seed
from app.services.tasking import get_task, mark_task_failed
from app.worker import run_once

BASE = "/api/v1"


def headers(user="U1003", role="customer", tenant="TENANT-DEMO"):
    return {"x-user-id":user,"x-user-role":role,"x-tenant-id":tenant}


SPECIALIST = headers("specialist-demo","refund_specialist")
MANAGER = headers("manager-demo","service_manager")
STAFF = headers("support-agent","agent")
ADMIN = headers("admin-demo","admin")


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(settings,"database_path",str(tmp_path/"day10.db"))
    monkeypatch.setattr(settings,"mock_mode",True)
    seed()
    with TestClient(app) as c:
        yield c


def start(client):
    r = client.post(BASE+"/chat",json={"message":"订单 O10003 我要退款"},headers=headers())
    assert r.status_code == 200
    task_id = r.json()["task_id"]
    assert run_once()
    assert get_task(task_id)["status"] == "waiting_approval"
    rows = fetch_all("SELECT * FROM approval_records WHERE task_id=? ORDER BY sequence_no",(task_id,))
    assert len(rows) == 2
    return task_id,rows


def decide(client, row, actor, status="approved", **body):
    return client.post(BASE+f"/approvals/{row['id']}/decision",headers=actor,
                       json={"status":status,"comment":"审核订单及风险后决定",**body})


def audit():
    return fetch_all("SELECT * FROM audit_logs WHERE action='approval_decided' ORDER BY id")


def events(task_id,kind=None):
    rows = fetch_all("SELECT * FROM task_events WHERE task_id=? ORDER BY id",(task_id,))
    return [x for x in rows if kind is None or x["event_type"]==kind]


def refunds():
    return fetch_all("SELECT * FROM refund_requests WHERE order_id='O10003'")


def test_role_specific_queue_and_order(client):
    tid,rows = start(client)
    allrows = client.get(BASE+"/approvals",headers=STAFF).json()
    assert len(allrows)==2 and not any(r["can_decide"] for r in allrows)
    mine = client.get(BASE+"/approvals?actionable=true",headers=SPECIALIST).json()
    assert [r["id"] for r in mine]==[rows[0]["id"]]
    assert mine[0]["amount"]==12999
    assert client.get(BASE+"/approvals?actionable=true",headers=MANAGER).json()==[]
    assert decide(client,rows[1],MANAGER).status_code==409
    assert decide(client,rows[0],SPECIALIST).json()["task_status"]=="waiting_approval"
    assert [r["id"] for r in client.get(BASE+"/approvals?actionable=true",headers=MANAGER).json()]==[rows[1]["id"]]
    assert not refunds()
    assert get_task(tid)["status"]=="waiting_approval"


@pytest.mark.parametrize("role",["customer","agent","admin","service_manager","guest"])
def test_wrong_role_cannot_approve_first_step(client,role):
    tid,rows=start(client)
    assert decide(client,rows[0],headers("actor",role)).status_code==403
    assert not audit() and not refunds()
    assert get_task(tid)["status"]=="waiting_approval"


def test_same_actor_cannot_approve_twice_even_if_role_changes(client):
    tid,rows=start(client)
    assert decide(client,rows[0],SPECIALIST).status_code==200
    response = decide(client,rows[1],headers("specialist-demo","service_manager"))
    assert response.status_code==403
    assert response.json()["detail"]=="DISTINCT_APPROVER_REQUIRED"
    assert get_task(tid)["status"]=="waiting_approval"


def test_requester_cannot_approve_own_refund(client):
    _,rows=start(client)
    assert decide(client,rows[0],headers("U1003","refund_specialist")).json()["detail"]=="SELF_APPROVAL_FORBIDDEN"


def test_actor_in_body_cannot_override_context(client):
    _,rows=start(client)
    assert decide(client,rows[0],SPECIALIST,approver_user_id="different").status_code==403
    assert not audit()
    assert decide(client,rows[0],SPECIALIST,approver_user_id="specialist-demo").status_code==200
    assert audit()[0]["actor_id"]=="specialist-demo"


def test_tenant_isolation(client):
    _,rows=start(client)
    foreign = headers("specialist-demo","refund_specialist","OTHER")
    assert client.get(BASE+"/approvals",headers=foreign).json()==[]
    assert decide(client,rows[0],foreign).status_code==404


@pytest.mark.parametrize("body",[{"comment":""},{"comment":"   "},{"comment":"x"*501},{"status":"cancelled"}])
def test_input_validation(client,body):
    _,rows=start(client)
    assert decide(client,rows[0],SPECIALIST,**body).status_code==422
    assert not audit()


def test_completed_chain_records_actor_role_and_resumes_once(client):
    tid,rows=start(client)
    first=decide(client,rows[0],SPECIALIST).json()
    assert first["approval"]["decided_by_role"]=="refund_specialist"
    assert first["approval"]["approver_user_id"]=="specialist-demo"
    last=decide(client,rows[1],MANAGER).json()
    assert last["task_status"]=="resume_pending"
    assert not refunds()
    assert len(audit())==2
    assert loads(audit()[0]["detail_json"],{})["assessment_at_decision"]["amount"]==12999
    assert len(events(tid,"approval_decided"))==2
    assert len(events(tid,"approval_resume_queued"))==1
    assert decide(client,rows[1],MANAGER).status_code==409
    assert run_once()
    assert get_task(tid)["result"]["outcome"]=="refund_submitted"
    assert len(refunds())==1
    assert not run_once()


def test_rejection_cancels_following_stages_and_never_refunds(client):
    tid,rows=start(client)
    result=decide(client,rows[0],SPECIALIST,"rejected").json()
    assert [r["status"] for r in result["all"]]==["rejected","cancelled"]
    detail=loads(audit()[0]["detail_json"],{})
    assert detail["cancelled_approval_ids"]==[rows[1]["id"]]
    assert run_once()
    assert get_task(tid)["result"]["outcome"]=="approval_rejected"
    assert not refunds()


def test_supervisor_rejection_after_first_approval(client):
    tid,rows=start(client)
    assert decide(client,rows[0],SPECIALIST).status_code==200
    assert decide(client,rows[1],MANAGER,"rejected").status_code==200
    assert run_once()
    assert get_task(tid)["result"]["outcome"]=="approval_rejected"
    assert not refunds()


def test_concurrent_decision_only_one_audit_and_resume(client):
    tid,rows=start(client)
    assert decide(client,rows[0],SPECIALIST).status_code==200
    with ThreadPoolExecutor(2) as pool:
        result=list(pool.map(lambda _:decide(client,rows[1],MANAGER).status_code,range(2)))
    assert sorted(result)==[200,409]
    assert len(audit())==2
    assert len(events(tid,"approval_resume_queued"))==1
    assert run_once() and not run_once()
    assert len(refunds())==1


def test_approval_audit_failure_rolls_back_all_changes(client):
    tid,rows=start(client)
    execute("""CREATE TRIGGER reject_approval_audit BEFORE INSERT ON audit_logs
               WHEN NEW.action='approval_decided'
               BEGIN SELECT RAISE(ABORT,'test failure'); END""")
    with TestClient(app,raise_server_exceptions=False) as failing:
        assert decide(failing,rows[0],SPECIALIST,"rejected").status_code==500
    assert [r["status"] for r in fetch_all("SELECT * FROM approval_records ORDER BY sequence_no")]==["pending","pending"]
    assert get_task(tid)["status"]=="waiting_approval"
    assert not events(tid,"approval_decided")


@pytest.mark.parametrize("corruption",["legacy_role","same_actor","requester","wrong_role","sequence"])
def test_resume_rechecks_role_evidence(client,corruption):
    tid,rows=start(client)
    assert decide(client,rows[0],SPECIALIST).status_code==200
    assert decide(client,rows[1],MANAGER).status_code==200
    updates={
        "legacy_role":("decided_by_role",None),
        "same_actor":("approver_user_id","specialist-demo"),
        "requester":("approver_user_id","U1003"),
        "wrong_role":("decided_by_role","agent"),
        "sequence":("sequence_no",3),
    }
    column,value=updates[corruption]
    execute(f"UPDATE approval_records SET {column}=? WHERE id=?",(value,rows[1]["id"]))
    assert run_once()
    assert get_task(tid)["result"]["outcome"]=="manual_review"
    assert not refunds()


@pytest.mark.parametrize("suffix",["","/events","/event-log"])
def test_task_endpoints_deny_other_users_and_tenants(client,suffix):
    tid,_=start(client)
    path=BASE+f"/tasks/{tid}"+suffix
    assert client.get(path,headers=headers("U1002")).status_code==403
    assert client.get(path,headers=headers("U1003",tenant="OTHER")).status_code==404
    assert client.get(path,headers=headers("viewer","guest")).status_code==403
    assert client.get(BASE+"/tasks/no-such-task"+suffix,headers=headers()).status_code==404


def test_customer_own_task_and_event_log_cursor(client):
    tid,rows=start(client)
    assert client.get(BASE+f"/tasks/{tid}",headers=headers()).status_code==200
    assert client.get(BASE+f"/tasks/{tid}",headers=MANAGER).status_code==200
    path=BASE+f"/tasks/{tid}/event-log"
    page=client.get(path+"?limit=2",headers=headers()).json()
    assert len(page)==2
    next_page=client.get(path+f"?after={page[-1]['id']}",headers=headers()).json()
    assert next_page and all(x["id"]>page[-1]["id"] for x in next_page)
    assert client.get(path+"?after=-1",headers=headers()).status_code==422
    assert decide(client,rows[0],SPECIALIST).status_code==200
    event=[e for e in client.get(path,headers=headers()).json() if e["event_type"]=="approval_decided"][0]
    assert "comment" not in event["payload"] and "approver_user_id" not in event["payload"]
    assert decide(client,rows[1],MANAGER).status_code==200
    assert run_once()
    stream=client.get(BASE+f"/tasks/{tid}/events",headers=headers())
    assert stream.status_code==200 and "task_completed" in stream.text


def test_worker_failure_event(client):
    tid,_=start(client)
    mark_task_failed(tid,"test failure")
    assert get_task(tid)["status"]=="failed"
    assert len(events(tid,"task_failed"))==1


def test_existing_database_migration_preserves_legacy_records(client):
    tid,rows=start(client)
    # Emulate the original Day 09 table by dropping the new nullable column.
    execute("ALTER TABLE approval_records DROP COLUMN decided_by_role")
    init_schema()
    init_schema()
    columns=[r["name"] for r in fetch_all("PRAGMA table_info(approval_records)")]
    assert columns.count("decided_by_role")==1
    assert fetch_one("SELECT decided_by_role FROM approval_records WHERE id=?",(rows[0]["id"],))["decided_by_role"] is None
    assert get_task(tid)["status"]=="waiting_approval"


def test_review_roles_cannot_read_unrelated_complaint_tasks(client):
    result = client.post(BASE+"/chat",json={"message":"订单 O10005 我要投诉"},headers=headers("U1005"))
    assert result.status_code == 200
    path = BASE+f"/tasks/{result.json()['task_id']}"
    assert client.get(path,headers=MANAGER).status_code == 403
    assert client.get(path,headers=SPECIALIST).status_code == 403
    assert client.get(path,headers=STAFF).status_code == 200


def test_legacy_first_approval_does_not_authorize_execution(client):
    tid,rows=start(client)
    execute("UPDATE approval_records SET status='approved',approver_user_id='old-agent' WHERE id=?",
            (rows[0]["id"],))
    assert decide(client,rows[1],MANAGER).status_code==200
    assert run_once()
    assert get_task(tid)["result"]["outcome"]=="manual_review"
    assert not refunds()
