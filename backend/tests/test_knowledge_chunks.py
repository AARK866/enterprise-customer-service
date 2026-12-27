"""Day 12: chunk indexing, citation fidelity and version/tenant isolation."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from hashlib import sha256

import pytest
from fastapi.testclient import TestClient

from app.db.database import connect, execute, fetch_all, fetch_one, loads
from app.db.schema import init_schema
from app.main import app
from app.rag.chunking import CHUNK_SIZE, CHUNK_OVERLAP, ALGORITHM_VERSION, make_chunks
from app.rag.hybrid import retrieve
from app.services.knowledge_service import today_utc
from test_knowledge_service import client, h, ADMIN, BASE, create, change, search


def chunks(client, row, actor=ADMIN):
    return client.get(f"{BASE}/{row['id']}/chunks", headers=actor)


def rebuild(client, row, actor=ADMIN, reason="修复索引"):
    return client.post(f"{BASE}/{row['id']}/reindex", headers=actor, json={"reason":reason})


@pytest.mark.parametrize("text", ["", " \t\n", None])
def test_empty_text(text):
    assert make_chunks("D", text) == []


@pytest.mark.parametrize("text", ["短文档", "中"*500, "a"*501, "中🙂𠀀"*400,
    ("政策正文。"+"甲"*253+"\n"+"乙"*400)*4, " " * 500 + "xyz"])
def test_chunk_lengths_offsets_overlap_and_reconstruction(text):
    rows=make_chunks("D",text)
    assert rows == make_chunks("D",text)
    assert rows[0]["start_offset"]==0
    assert rows[-1]["end_offset"]==len(text)
    joined=""
    for i,row in enumerate(rows):
        assert row["chunk_index"]==i
        assert row["id"]==f"D:chunk:{i:04d}"
        assert row["algorithm_version"]==ALGORITHM_VERSION
        a,b=row["start_offset"],row["end_offset"]
        assert 0 < b-a <= CHUNK_SIZE
        assert row["content"]==text[a:b]
        assert row["content_sha256"]==sha256(text[a:b].encode()).hexdigest()
        if i:
            assert a==rows[i-1]["end_offset"]-CHUNK_OVERLAP
            joined+=row["content"][CHUNK_OVERLAP:]
        else:
            joined=row["content"]
    assert joined==text


def test_prefer_natural_break():
    rows=make_chunks("D","甲"*350+"。"+"乙"*490)
    assert rows[0]["end_offset"]==351
    assert rows[1]["start_offset"]==271


def test_existing_rows_backfilled_and_idempotent(client):
    old=fetch_all("SELECT * FROM knowledge ORDER BY id")
    execute("DELETE FROM knowledge_chunks")
    init_schema()
    first=fetch_all("SELECT * FROM knowledge_chunks ORDER BY id")
    init_schema()
    assert first==fetch_all("SELECT * FROM knowledge_chunks ORDER BY id")
    assert old==fetch_all("SELECT * FROM knowledge ORDER BY id")
    assert len(first)==len(old)
    assert all(c["content"]==next(d["content"] for d in old if d["id"]==c["knowledge_id"]) for c in first)


def test_create_draft_keeps_full_text_and_indexes_before_publish(client):
    text="前言。"+"甲"*1100+"\n尾段 uniquetail"
    row=create(client,content=text).json()
    assert row["content"]==text and row["chunk_count"]>=3
    response=chunks(client,row)
    assert response.status_code==200
    assert response.json()["items"]==make_chunks(row["id"],text)
    assert response.json()["chunk_count"]==row["chunk_count"]
    audit=fetch_one("SELECT detail_json FROM audit_logs WHERE action='knowledge_draft_created'")
    assert loads(audit["detail_json"])["chunk_count"]==row["chunk_count"]
    assert search(client,"uniquetail")==[]
    assert change(client,row).status_code==200
    matches=search(client,"uniquetail")
    assert len(matches)==1 and matches[0]["id"]==row["id"]
    hit=matches[0]
    assert hit["chunk_index"]>0 and hit["content"]==text[hit["start_offset"]:hit["end_offset"]]
    assert hit["chunk_id"]==make_chunks(row["id"],text)[hit["chunk_index"]]["id"]
    assert hit["chunk_sha256"]==sha256(hit["content"].encode()).hexdigest()
    assert len(hit["content"])<=CHUNK_SIZE and hit["content"]!=text


def test_multiple_chunks_same_document_have_distinct_ids(client):
    row=create(client,content=(" matchword "+"x"*300+"。")*6).json()
    assert change(client,row).status_code==200
    hits=search(client,"matchword",top_n=20)
    assert len(hits)>1
    assert set(h["id"] for h in hits)=={row["id"]}
    assert len(set(h["chunk_id"] for h in hits))==len(hits)
    assert hits==search(client,"matchword",top_n=20)
    assert len(search(client,"matchword",top_n=1))==1


def test_metadata_only_is_not_body_evidence(client):
    row=create(client,title="titleonly",keywords=["keywordonly"],content="无关正文").json()
    assert change(client,row).status_code==200
    assert search(client,"titleonly")==[]
    assert search(client,"keywordonly")==[]


@pytest.mark.parametrize("role", ["customer","refund_specialist","service_manager"])
def test_customer_side_cannot_view_hidden_chunks(client,role):
    row=create(client).json()
    assert chunks(client,row,h(role)).status_code==404
    assert chunks(client,row,h("agent")).status_code==200
    assert change(client,row).status_code==200
    assert chunks(client,row,h(role)).status_code==200
    assert change(client,row,expected="active",target="inactive").status_code==200
    assert chunks(client,row,h(role)).status_code==404


def test_future_active_legacy_doc_still_hidden(client):
    row=create(client,effective_from=(today_utc()+timedelta(days=1)).isoformat()).json()
    execute("UPDATE knowledge SET status='active' WHERE id=?",(row["id"],))
    assert chunks(client,row,h()).status_code==404
    assert chunks(client,row,h("agent")).status_code==200
    assert search(client)==[]


@pytest.mark.parametrize("role", ["customer","agent","refund_specialist","service_manager","guest"])
def test_not_admin_cannot_rebuild(client,role):
    row=create(client).json()
    assert rebuild(client,row,h(role)).status_code==403


def test_cross_tenant_read_rebuild_and_search(client):
    owner=h("admin","TENANT-B")
    row=create(client,actor=owner).json()
    assert chunks(client,row).status_code==404
    assert rebuild(client,row).status_code==404
    assert chunks(client,row,h("guest","TENANT-B")).status_code==403
    assert change(client,row,actor=owner).status_code==200
    assert chunks(client,row,h()).status_code==404
    assert chunks(client,row,h(tenant="TENANT-B")).status_code==200
    assert search(client)==[]
    assert search(client,actor=h(tenant="TENANT-B"))[0]["id"]==row["id"]


def test_rebuild_repairs_partial_index_and_preserves_document(client):
    row=create(client,content="甲"*1100).json()
    before=fetch_one("SELECT * FROM knowledge WHERE id=?",(row["id"],))
    execute("DELETE FROM knowledge_chunks WHERE knowledge_id=? AND chunk_index=1",(row["id"],))
    assert change(client,row).json()["detail"]=="KNOWLEDGE_CHUNKS_NOT_READY"
    result=rebuild(client,row).json()
    assert result=={"knowledge_id":row["id"],"changed":True,"chunk_count":row["chunk_count"]}
    assert chunks(client,row).json()["items"]==make_chunks(row["id"],row["content"])
    assert fetch_one("SELECT * FROM knowledge WHERE id=?",(row["id"],))==before
    assert rebuild(client,row).json()["changed"] is False
    audits=fetch_all("SELECT * FROM audit_logs WHERE action='knowledge_chunks_reindexed'")
    assert len(audits)==1
    assert loads(audits[0]["detail_json"])["reason"]=="修复索引"
    assert change(client,row).status_code==200


def test_reindex_updates_corrupt_chunk_and_keeps_id(client):
    row=create(client).json()
    original=chunks(client,row).json()["items"]
    execute("UPDATE knowledge_chunks SET content='坏数据' WHERE knowledge_id=?",(row["id"],))
    assert change(client,row).status_code==409
    assert rebuild(client,row).json()["changed"]
    assert chunks(client,row).json()["items"]==original


def test_reindex_audit_failure_rolls_back(client):
    row=create(client,content="甲"*1100).json()
    execute("DELETE FROM knowledge_chunks WHERE knowledge_id=? AND chunk_index=1",(row["id"],))
    before=chunks(client,row).json()["items"]
    execute("""CREATE TRIGGER reject_reindex_audit BEFORE INSERT ON audit_logs
        WHEN NEW.action='knowledge_chunks_reindexed' BEGIN SELECT RAISE(ABORT,'test failure'); END""")
    # No document migration runs here (the TestClient is not entered again).
    failing=TestClient(app,raise_server_exceptions=False)
    assert rebuild(failing,row).status_code==500
    assert chunks(client,row).json()["items"]==before


def test_import_chunk_insert_failure_rolls_back_document(client):
    execute("""CREATE TRIGGER reject_chunk BEFORE INSERT ON knowledge_chunks
        BEGIN SELECT RAISE(ABORT,'test failure'); END""")
    failing=TestClient(app,raise_server_exceptions=False)
    assert create(failing).status_code==500
    assert fetch_all("SELECT * FROM knowledge WHERE document_key='test-manual'")==[]
    assert fetch_all("SELECT * FROM audit_logs WHERE action='knowledge_draft_created'")==[]


def test_concurrent_reindex_is_idempotent(client):
    row=create(client,content="甲"*950).json()
    execute("DELETE FROM knowledge_chunks WHERE knowledge_id=?",(row["id"],))
    with ThreadPoolExecutor(max_workers=4) as pool:
        outcomes=list(pool.map(lambda _:rebuild(client,row).json(), range(4)))
    assert sum(r["changed"] for r in outcomes)==1
    assert len(fetch_all("SELECT * FROM audit_logs WHERE action='knowledge_chunks_reindexed'"))==1
    assert chunks(client,row).json()["items"]==make_chunks(row["id"],row["content"])


def test_blank_reindex_reason(client):
    row=create(client).json()
    assert rebuild(client,row,reason="  ").status_code==422


def test_retired_chunks_preserved_but_not_retrieved(client):
    a=create(client,content="oldmatch"+" 甲"*600).json()
    assert change(client,a).status_code==200
    b=create(client,version="v2",content="newmatch"+" 乙"*600).json()
    assert change(client,b).status_code==200
    assert chunks(client,a).json()["chunk_count"]==a["chunk_count"]
    assert search(client,"oldmatch")==[]
    assert search(client,"newmatch")[0]["id"]==b["id"]


def test_faq_citation_points_to_actual_slice(client):
    text="甲"*1000+"。电子发票怎么开？ 专属指引。"
    owner=h("admin","TENANT-B")
    row=create(client,actor=owner,content=text).json()
    assert change(client,row,actor=owner).status_code==200
    faq=client.post("/api/v1/chat",headers=h(tenant="TENANT-B"),
                    json={"message":"电子发票怎么开？"}).json()
    citation=faq["citations"][0]
    assert citation["id"]==row["id"] and citation["chunk_index"]>0
    assert faq["answer"]==text[citation["start_offset"]:citation["end_offset"]]
    assert citation["chunk_id"]==make_chunks(row["id"],text)[citation["chunk_index"]]["id"]
