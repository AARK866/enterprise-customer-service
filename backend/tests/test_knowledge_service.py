"""Day 11: immutable knowledge versions, tenant scope and safe retrieval."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from hashlib import sha256
import sqlite3

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.db.database import execute, fetch_all, fetch_one, loads
from app.db.schema import init_schema
from app.main import app
from app.rag.hybrid import retrieve
from app.scripts_seed import seed
from app.services.knowledge_service import today_utc
from app.workflow.service_graph import _node_knowledge

BASE="/api/v1/knowledge"


def h(role="customer",tenant="TENANT-DEMO"):
    return {"x-user-id":f"test-{role}","x-user-role":role,"x-tenant-id":tenant}


ADMIN=h("admin")


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(settings,"database_path",str(tmp_path/"day11.db"))
    monkeypatch.setattr(settings,"mock_mode",True)
    seed()
    with TestClient(app) as c:
        yield c


def body(**changes):
    return {
        "document_key":"test-manual", "category":"invoice","product_type":"all",
        "title":"电子发票测试说明","version":"v1","effective_from":today_utc().isoformat(),
        "content":"电子发票可以通过专用演示入口申请。 zqxvunique",
        "keywords":["电子发票","演示入口","电子发票"],"source_name":"guide.md",
        **changes,
    }


def create(client,actor=ADMIN,**overrides):
    return client.post(BASE,json=body(**overrides),headers=actor)


def change(client,row,expected="draft",target="active",actor=ADMIN,reason="核对后确认"):
    return client.patch(f"{BASE}/{row['id']}/status",json={
        "expected_status":expected,"status":target,"reason":reason},headers=actor)


def search(client,query="zqxvunique",actor=None,**filters):
    result=client.get(BASE+"/search",params={"q":query,**filters},headers=actor or h())
    assert result.status_code==200,result.text
    return result.json()["items"]


def test_seed_versions_preserved_and_customer_scope(client):
    allrows=client.get(BASE,headers=ADMIN).json()
    assert len(allrows)==4
    refund=[r for r in allrows if r["category"]=="refund"]
    assert {r["document_key"] for r in refund}=={"refund-electronics-policy"}
    assert {r["status"] for r in refund}=={"active","inactive"}
    customer=client.get(BASE,headers=h()).json()
    assert len(customer)==3
    assert all(r["status"]=="active" for r in customer)
    assert client.get(BASE+"?status=inactive",headers=h()).status_code==403
    assert client.get(BASE,headers=h("agent")).json()==allrows


def test_draft_not_retrievable_until_published(client):
    res=create(client)
    assert res.status_code==201,res.text
    row=res.json()
    assert row["status"]=="draft"
    assert row["keywords"]==["电子发票","演示入口"]
    assert row["content_sha256"]==sha256(row["content"].encode()).hexdigest()
    assert row["source_name"]=="guide.md"
    assert search(client)==[]
    assert search(client,actor=ADMIN)==[]
    assert all(r["id"]!=row["id"] for r in client.get(BASE,headers=h()).json())
    assert change(client,row).status_code==200
    assert [r["id"] for r in search(client)]==[row["id"]]


def test_publish_new_version_retires_previous_and_audits(client):
    v1=create(client).json()
    assert change(client,v1).status_code==200
    v2=create(client,version="v2",content="新版测试手册 zqxvnew").json()
    result=change(client,v2).json()
    assert result["retired_ids"]==[v1["id"]]
    assert fetch_one("SELECT status FROM knowledge WHERE id=?",(v1["id"],))["status"]=="inactive"
    assert search(client)==[]
    assert [r["id"] for r in search(client,"zqxvnew")]==[v2["id"]]
    audits=fetch_all("SELECT * FROM audit_logs WHERE action='knowledge_status_changed' ORDER BY id")
    assert len(audits)==2
    audit=loads(audits[-1]["detail_json"],{})
    assert audit["retired_ids"]==[v1["id"]] and audit["reason"]=="核对后确认"
    assert audit["content_sha256"]==v2["content_sha256"]


def test_seed_known_document_replacement(client):
    res=create(client,document_key="electronic-invoice-guide",version="2026-v2")
    assert res.status_code==201
    assert change(client,res.json()).json()["retired_ids"]==["KB-INVOICE-V1"]


def test_retire_draft_or_active_is_terminal(client):
    row=create(client).json()
    assert change(client,row,target="inactive").status_code==200
    assert change(client,row,expected="inactive").status_code==409
    row=create(client,version="v2").json()
    assert change(client,row).status_code==200
    assert change(client,row,expected="active",target="inactive").status_code==200
    assert search(client)==[]


def test_future_date_cannot_publish_and_legacy_future_not_retrieved(client):
    tomorrow=(today_utc()+timedelta(days=1)).isoformat()
    row=create(client,effective_from=tomorrow).json()
    assert change(client,row).status_code==409
    execute("UPDATE knowledge SET status='active' WHERE id=?",(row["id"],))
    assert search(client)==[]
    assert all(r["id"]!=row["id"] for r in client.get(BASE,headers=h()).json())


def test_invalid_legacy_date_excluded(client):
    row=create(client).json()
    execute("UPDATE knowledge SET status='active',effective_from='invalid' WHERE id=?",(row["id"],))
    assert search(client)==[]


def test_older_effective_date_cannot_replace_current(client):
    first=create(client).json()
    assert change(client,first).status_code==200
    old=create(client,version="old",effective_from=(today_utc()-timedelta(days=1)).isoformat()).json()
    response=change(client,old)
    assert response.status_code==409
    assert response.json()["detail"]=="KNOWLEDGE_OLDER_EFFECTIVE_DATE"


@pytest.mark.parametrize("role",["customer","agent","refund_specialist","service_manager","guest"])
def test_non_admin_cannot_import_or_publish(client,role):
    assert create(client,actor=h(role)).status_code==403
    row=create(client).json()
    assert change(client,row,actor=h(role)).status_code==403


def test_guest_cannot_list_search_or_faq(client):
    assert client.get(BASE,headers=h("guest")).status_code==403
    assert client.get(BASE+"/search?q=发票",headers=h("guest")).status_code==403
    assert client.post("/api/v1/chat",json={"message":"电子发票怎么开？"},headers=h("guest")).status_code==403


def test_tenant_isolation_for_read_write_and_faq(client):
    other_admin=h("admin","TENANT-B")
    row=create(client,actor=other_admin,content="电子发票怎么开：租户B专属 zqxvunique").json()
    assert change(client,row,actor=ADMIN).status_code==404
    assert change(client,row,actor=other_admin).status_code==200
    assert search(client)==[]
    assert [r["id"] for r in search(client,actor=h(tenant="TENANT-B"))]==[row["id"]]
    assert len(client.get(BASE,headers=other_admin).json())==1
    assert all(r["id"]!=row["id"] for r in client.get(BASE,headers=ADMIN).json())
    faq=client.post("/api/v1/chat",headers=h(tenant="TENANT-B"),json={"message":"电子发票怎么开？"}).json()
    assert faq["citations"][0]["id"]==row["id"]
    assert "租户B" in faq["answer"]
    assert create(client).status_code==201  # Same document key and version in another tenant.


def test_faq_invoice_and_no_evidence_fallback(client):
    faq=client.post("/api/v1/chat",headers=h(),json={"message":"电子发票怎么开？"}).json()
    assert faq["citations"]==[{"id":"KB-INVOICE-V1","document_key":"electronic-invoice-guide",
        "title":"电子发票开具说明","version":"2026-v1","effective_from":"2026-01-01",
        "chunk_id":"KB-INVOICE-V1:chunk:0000","chunk_index":0,"start_offset":0,"end_offset":len(faq["answer"])}]
    assert "税号" in faq["answer"]
    empty=client.post("/api/v1/chat",headers=h(tenant="NO-DOCS"),json={"message":"怎么开发票？"}).json()
    assert empty["citations"]==[] and "没有足够依据" in empty["answer"]


def test_retrieval_requires_term_match_and_version_visibility(client):
    assert retrieve("zzzznohit") == []
    results=retrieve("电子商品退款政策",category="refund",product_type="electronics")
    assert [r["id"] for r in results]==["KB-REFUND-V3"]
    assert retrieve("电子商品退款政策",category="refund",product_type="appliance")==[]


def test_category_product_filter_and_workflow_tenant(client):
    row=create(client,actor=h("admin","TENANT-B"),category="refund",product_type="all").json()
    assert change(client,row,actor=h("admin","TENANT-B")).status_code==200
    assert [r["id"] for r in search(client,actor=h(tenant="TENANT-B"),category="refund",product_type="electronics")]==[row["id"]]
    assert search(client,actor=h(tenant="TENANT-B"),category="invoice")==[]
    result=_node_knowledge({"intent":"refund","message":"zqxvunique","order":{"product_type":"electronics"},"tenant_id":"TENANT-B"})
    assert [r["id"] for r in result["knowledge"]]==[row["id"]]


def test_duplicate_version_and_scope_immutable(client):
    assert create(client).status_code==201
    assert create(client).status_code==409
    assert create(client,version="v2",category="refund").status_code==409
    assert create(client,version="v3",product_type="electronics").status_code==409


@pytest.mark.parametrize("override",[
    {"document_key":"../x"},{"version":"a b"},{"title":"   "},{"content":"  "},
    {"content":"x"*20001},{"content":"\x00binary"},{"effective_from":"2026-02-30"},
    {"source_name":"../guide.md"},{"source_name":"guide.pdf"},{"source_name":"C:\\guide.md"},
    {"keywords":[" "]},{"keywords":["a"]*31},{"category":"Wrong"},
])
def test_validation(client,override):
    assert create(client,**override).status_code==422


def test_filter_pagination_and_invalid_params(client):
    assert len(client.get(BASE+"?limit=1&offset=1",headers=ADMIN).json())==1
    assert len(client.get(BASE+"?category=refund&document_key=refund-electronics-policy",headers=ADMIN).json())==2
    assert client.get(BASE+"?limit=0",headers=ADMIN).status_code==422
    assert client.get(BASE+"/search?q=x&top_n=0",headers=ADMIN).status_code==422


def test_concurrent_duplicate_import_only_one_record(client):
    with ThreadPoolExecutor(2) as pool:
        replies=list(pool.map(lambda _:create(client).status_code,range(2)))
    assert sorted(replies)==[201,409]
    assert len(fetch_all("SELECT id FROM knowledge WHERE document_key='test-manual'"))==1


def test_concurrent_publish_same_version_is_idempotent_conflict(client):
    row=create(client).json()
    with ThreadPoolExecutor(2) as pool:
        replies=list(pool.map(lambda _:change(client,row).status_code,range(2)))
    assert sorted(replies)==[200,409]
    assert len(fetch_all("SELECT * FROM audit_logs WHERE action='knowledge_status_changed'"))==1


def test_two_concurrent_versions_only_one_active(client):
    rows=[create(client,version=v).json() for v in ("v1","v2")]
    with ThreadPoolExecutor(2) as pool:
        replies=list(pool.map(lambda r:change(client,r).status_code,rows))
    assert replies==[200,200]
    assert len(fetch_all("SELECT id FROM knowledge WHERE document_key='test-manual' AND status='active'"))==1


def test_audit_failure_rolls_back_retirement_and_publish(client):
    v1=create(client).json()
    assert change(client,v1).status_code==200
    v2=create(client,version="v2").json()
    execute("""CREATE TRIGGER reject_knowledge_audit BEFORE INSERT ON audit_logs
       WHEN NEW.action='knowledge_status_changed' BEGIN SELECT RAISE(ABORT,'fail'); END""")
    with TestClient(app,raise_server_exceptions=False) as failing:
        assert change(failing,v2).status_code==500
    assert fetch_one("SELECT status FROM knowledge WHERE id=?",(v1["id"],))["status"]=="active"
    assert fetch_one("SELECT status FROM knowledge WHERE id=?",(v2["id"],))["status"]=="draft"


def test_blank_status_reason_rejected(client):
    row=create(client).json()
    assert change(client,row,reason=" ").status_code==422


def test_day10_database_migration_preserves_original_records(tmp_path,monkeypatch):
    path=tmp_path/"old.db"
    with sqlite3.connect(path) as conn:
        conn.execute("""CREATE TABLE knowledge(id TEXT PRIMARY KEY,category TEXT,product_type TEXT,title TEXT,
          version TEXT,status TEXT,effective_from TEXT,content TEXT,keywords_json TEXT)""")
        conn.execute("INSERT INTO knowledge VALUES(?,?,?,?,?,?,?,?,?)",
          ("KB-REFUND-V2","refund","electronics","旧版退款","2025-v2","inactive","2025-01-01","旧内容","[]"))
        conn.execute("INSERT INTO knowledge VALUES(?,?,?,?,?,?,?,?,?)",
          ("CUSTOM-DOC","invoice","all","旧别名","v1","active","2025-01-01","自定义内容","[]"))
    monkeypatch.setattr(settings,"database_path",str(path))
    init_schema()
    init_schema()
    rows={row["id"]:row for row in fetch_all("SELECT * FROM knowledge")}
    assert len(rows)==2
    assert rows["KB-REFUND-V2"]["document_key"]=="refund-electronics-policy"
    assert rows["KB-REFUND-V2"]["status"]=="inactive"
    custom=rows["CUSTOM-DOC"]
    assert custom["document_key"].startswith("legacy-")
    assert custom["tenant_id"]=="TENANT-DEMO" and custom["content"]=="自定义内容"
    assert custom["content_sha256"]==sha256("自定义内容".encode()).hexdigest()


def test_trace_explorer_does_not_leak_retrieved_knowledge(client):
    from app.core.security import SecurityContext
    from app.services.tasking import create_task,trace_step

    for tenant,marker in (("TENANT-DEMO","public-demo-tenant"),("TENANT-B","secret-other-tenant")):
        task=create_task(SecurityContext("U1001",tenant,"customer"),"refund",{"message":"faq"})
        trace_step(task["trace_id"],"retrieve_policy",{},lambda:{"knowledge":[marker]})
    # An orphan trace has no verified tenant ownership.
    trace_step("trace-no-task","retrieve_policy",{},lambda:{"knowledge":["unscoped"]})
    assert client.get("/api/v1/traces",headers=h()).status_code==403
    response=client.get("/api/v1/traces",headers=h("agent"))
    assert response.status_code==200
    assert [row["output"]["knowledge"] for row in response.json()]==[["public-demo-tenant"]]
    response=client.get("/api/v1/traces",headers=h("admin","TENANT-B"))
    assert [row["output"]["knowledge"] for row in response.json()]==[["secret-other-tenant"]]
