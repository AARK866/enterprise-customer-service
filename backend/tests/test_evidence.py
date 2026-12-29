"""Day 15: bounded candidates, transparent reranking and verifiable context."""
import pytest

from app.core.config import settings
from app.db.database import execute, fetch_all
from app.db.schema import init_schema
from app.rag.evidence import candidate_limit, rerank_evidence, build_context
from app.rag.semantic_search import _semantic_hits
from app.workflow.service_graph import _node_knowledge, _node_answer
from app.llm.deepseek import client as llm
from test_knowledge_service import client, h, ADMIN, BASE, create, change
from test_embeddings import build


@pytest.fixture(autouse=True)
def demo_config(monkeypatch):
    # Never contact a real provider even if the developer configured a remote .env.
    for key,value in {"embedding_provider":"mock","embedding_model":"mock-concepts-v1",
                      "embedding_dimensions":32,"embedding_min_similarity":.55,
                      "rag_default_mode":"hybrid","rag_rerank_enabled":True,
                      "rag_min_evidence_strength":.20,"rag_context_chars":1200}.items():
        monkeypatch.setattr(settings,key,value)


def row(key,content,*,doc=None,start=0,score=1.0,semantic=None):
    return {"id":doc or key,"document_key":doc or key,"title":key,"version":"1","effective_from":"2025-01-01",
            "chunk_id":key,"chunk_index":0,"start_offset":start,"end_offset":start+len(content),
            "content":content,"rerank_score":score,"semantic_score":semantic}


def query(client,q,rerank=True,**params):
    r=client.get(BASE+"/search",params={"q":q,"rerank":rerank,**params},headers=h())
    assert r.status_code==200,r.text
    return r.json()


@pytest.mark.parametrize(("top_n","expected"),[(1,20),(4,20),(5,25),(20,100),(1000,100)])
def test_candidate_limit(top_n,expected):
    assert candidate_limit(top_n)==expected


def test_bounded_dense_exact_top_k_and_tie_ranks():
    rows=[row(f"c{i:03}","x") for i in range(80)]
    vectors={r["chunk_id"]:[1.0,0.0] if i%2==0 else [0.6,0.8] for i,r in enumerate(rows)}
    vectors["c001"]=[0.0,0.0]
    full=sorted(_semantic_hits([1,0],rows,vectors,.55),key=lambda r:(-r["semantic_score"],r["chunk_id"]))
    bounded=_semantic_hits([1,0],rows,vectors,.55,limit=20)
    assert bounded==full[:20]
    assert all(r["semantic_rank"]==1 for r in bounded)
    assert len(full)==79


def test_rerank_rewards_full_phrase_and_preserves_original_fields():
    candidates=[row("a","refund filler",score=1),row("b","refund policy",score=.9)]
    final,meta=rerank_evidence("refund policy",candidates,2)
    assert [r["chunk_id"] for r in final]==["b","a"]
    assert final[0]["initial_rank"]==2 and final[0]["evidence_rank"]==1
    assert final[0]["phrase_match"] and final[0]["query_coverage"]==1
    assert final[0]["initial_score"]==.9 and final[0]["rerank_score"]==.9
    assert final[0]["evidence_score"]==pytest.approx(.6*.9+.3+.1)
    assert "evidence_score" not in candidates[0]
    assert meta["candidate_count"]==2 and meta["returned_chunks"]==2


def test_filter_weak_but_keep_semantic_only_candidate():
    candidates=[row("weak","refund",score=1.0),
                row("semantic","未发货可退钱",score=.9,semantic=.85),
                row("unrelated","galaxy",score=.8)]
    final,meta=rerank_evidence("refund policy price shipping delivery",candidates,5,min_strength=.3)
    assert [r["chunk_id"] for r in final]==["semantic"]
    assert final[0]["query_coverage"]==0
    assert final[0]["evidence_strength"]==.85
    assert meta["filtered_low_relevance"]==2


def test_exact_duplicate_across_documents_and_not_distinct_numeric_values():
    candidates=[row("a","Refund Policy 5 days"),row("b","ＲＥＦＵＮＤ policy 5 days"),
                row("c","Refund Policy 7 days")]
    final,meta=rerank_evidence("refund policy",candidates,10)
    assert [r["chunk_id"] for r in final]==["a","c"]
    assert meta["deduplicated"]==1
    assert final[1]["content"]=="Refund Policy 7 days"


def test_dedup_only_high_overlap_within_same_version():
    text="退款"+"甲"*438+"退款"+"乙"*72
    candidates=[row("a",text[:500],doc="v1",start=0),row("b",text[420:],doc="v1",start=420),
                row("c",text[400:],doc="v2",start=400)]
    final,meta=rerank_evidence("退款",candidates,5)
    assert [r["chunk_id"] for r in final]==["a","c"]
    assert meta["deduplicated"]==1


def test_ordinary_overlapping_adjacent_chunks_retained():
    text=("退款"+"甲"*100+"退款"+"乙"*100)*6
    final,meta=rerank_evidence("退款",[row("a",text[:500],doc="v1"),
          row("b",text[420:920],doc="v1",start=420)],5)
    assert len(final)==2 and meta["deduplicated"]==0


def test_stable_order_and_limit_after_dedup():
    candidates=[row("a","refund"),row("b","refund"),row("c","refund policy"),row("d","refund result")]
    result,meta=rerank_evidence("refund",candidates,2)
    assert result==rerank_evidence("refund",candidates,2)[0]
    assert len(result)==2 and meta["deduplicated"]==1
    assert len({r["content"] for r in result})==2
    assert meta["candidate_count"]==4


def test_context_removes_overlap_with_exact_unicode_offsets():
    text=("中文🙂𠀀"+"退款政策")*200
    source=[row("a",text[:500],doc="v",start=0),row("b",text[420:920],doc="v",start=420)]
    context=build_context(source,1200)
    assert context["used_chars"]==920
    assert context["overlap_removed_chars"]==80
    assert context["source_chunks"]==2
    assert context["items"][1]["start_offset"]==500
    assert "".join(r["content"] for r in context["items"])==text[:920]
    for item in context["items"]:
        assert item["content"]==text[item["start_offset"]:item["end_offset"]]
    assert source[1]["start_offset"]==420  # immutable inputs


def test_context_can_split_source_around_already_used_middle():
    text="前段🙂"+"甲"*20+"中间"+"乙"*20+"结尾"
    middle=row("a",text[15:35],doc="v",start=15)
    outer=row("b",text,doc="v",start=0)
    context=build_context([middle,outer],200)
    assert context["fragment_count"]==3 and context["source_chunks"]==2
    assert context["used_chars"]==len(text)
    assert context["overlap_removed_chars"]==20
    assert [(r["start_offset"],r["end_offset"]) for r in context["items"]]==[(15,35),(0,15),(35,len(text))]
    assert all(r["content"]==text[r["start_offset"]:r["end_offset"]] for r in context["items"])


def test_context_budget_skips_whole_source_then_accepts_smaller_one():
    candidates=[row("a","甲"*110),row("b","乙"*70),row("c","丙"*20),row("d","丁"*15)]
    result=build_context(candidates,budget_chars=100,max_sources=2)
    assert [r["chunk_id"] for r in result["items"]]==["b","c"]
    assert result["used_chars"]==90
    assert result["budget_skipped_chunks"]==1 and result["omitted_chunks"]==2


def test_context_exact_duplicate_cross_doc_and_invalid_span():
    invalid=row("bad","wrong")
    invalid["end_offset"]=999
    result=build_context([invalid,row("a","same"),row("b","SAME")],100)
    assert result["source_chunks"]==1 and result["omitted_chunks"]==2
    assert result["overlap_removed_chars"]==4


def test_context_empty_and_too_small():
    assert build_context([],200)["items"]==[]
    result=build_context([row("a","甲"*100)],10)
    assert result["items"]==[] and result["budget_skipped_chunks"]==1


def test_new_index_migration_idempotent(client):
    execute("DROP INDEX idx_knowledge_embeddings_profile_dimensions")
    init_schema()
    init_schema()
    indexes={r["name"] for r in fetch_all("PRAGMA index_list(knowledge_embeddings)")}
    assert "idx_knowledge_embeddings_profile_dimensions" in indexes


def test_api_raw_vs_rerank_and_context(client):
    for key,text in [("policy-a","退款政策示例。"),("policy-b","退款政策示例。"),("policy-c","退款政策仅限未发货。")]:
        doc=create(client,document_key=key,category="demo",content=text).json()
        assert change(client,doc).status_code==200
    raw=query(client,"退款政策",rerank=False,category="demo")
    improved=query(client,"退款政策",category="demo")
    assert len(raw["items"])==3 and not raw["retrieval"]["rerank_enabled"]
    assert len(improved["items"])==2 and improved["retrieval"]["deduplicated"]==1
    assert improved["retrieval"]["candidate_count"]==3
    assert all("evidence_score" in h for h in improved["items"])
    assert improved["context"]["source_chunks"]==2
    assert all("evidence_score" not in h for h in raw["items"])


def test_default_agent_rerank_and_explicit_disable(client,monkeypatch):
    monkeypatch.setattr(settings,"rag_rerank_enabled",True)
    res=client.post("/api/v1/chat",headers=h(),json={"message":"电子发票怎么开？"}).json()
    assert res["retrieval"]["rerank_enabled"] is True
    assert res["citations"][0]["id"]=="KB-INVOICE-V1"
    state=_node_knowledge({"intent":"refund","message":"退款未发货","tenant_id":"TENANT-DEMO",
                          "order":{"product_type":"electronics"}})
    assert state["retrieval"]["rerank_enabled"] and state["knowledge_context"]["items"]
    monkeypatch.setattr(settings,"rag_rerank_enabled",False)
    state=_node_knowledge({"intent":"refund","message":"退款未发货","tenant_id":"TENANT-DEMO",
                          "order":{"product_type":"electronics"}})
    assert not state["retrieval"]["rerank_enabled"] and state["knowledge_context"]["items"]


def test_agent_llm_receives_bounded_context_not_entire_raw_chunks(monkeypatch):
    monkeypatch.setattr(settings,"mock_mode",False)
    sent={}
    def fake(system,prompt):
        sent.update(system=system,prompt=prompt)
        return "结果"
    monkeypatch.setattr(llm,"chat_text",fake)
    big=row("large","绝不传送"*100)
    short=row("small","经核对可以退款。")
    context=build_context([big,short],100)
    result=_node_answer({"message":"测试","knowledge":[big,short],"knowledge_context":context})
    assert result["answer"]=="结果"
    assert "经核对可以退款" in sent["prompt"] and "绝不传送" not in sent["prompt"]
    assert '"start_offset": 0' in sent["prompt"]
    assert "不得改变退款结果" in sent["system"]


def test_api_does_not_retrieve_corrupt_partial_citation(client):
    doc=create(client,category="demo",content="退款政策示例。").json()
    assert change(client,doc).status_code==200
    execute("UPDATE knowledge_chunks SET content='假造政策示例。' WHERE knowledge_id=?",(doc["id"],))
    assert query(client,"假造政策",category="demo",rerank=False)["items"]==[]
    assert query(client,"假造政策",category="demo",rerank=True)["items"]==[]


def test_enhanced_semantic_only_and_fallback_keep_metadata(client,monkeypatch):
    doc=create(client,category="demo",content="未发货订单可申请退款。").json()
    assert change(client,doc).status_code==200
    assert build(client,doc["id"]).status_code==200
    result=query(client,"货还没寄出想退钱",mode="semantic_hybrid",category="demo")
    assert result["items"][0]["id"]==doc["id"]
    assert result["items"][0]["query_coverage"]==0
    assert result["items"][0]["evidence_strength"]==pytest.approx(1)
    assert result["retrieval"]["candidate_limit_per_channel"]==25
    assert result["context"]["items"][0]["content"]==doc["content"]
    monkeypatch.setattr(settings,"embedding_provider","disabled")
    result=query(client,"未发货退款",mode="semantic_hybrid",category="demo")
    assert result["retrieval"]["fallback_reason"]=="EMBEDDING_DISABLED"
    assert result["retrieval"]["rerank_enabled"] and result["items"]


def test_batched_cache_lookup_over_200_authorized_chunks(client):
    total=0
    for i in range(5):
        doc=create(client,document_key=f"batch-{i}",category="demo",content="退款"+"甲"*19990).json()
        assert change(client,doc).status_code==200
        assert build(client,doc["id"]).status_code==200
        total+=doc["chunk_count"]
    assert total>200
    r=query(client,"退钱",mode="semantic",category="demo")
    assert r["retrieval"]["eligible_chunks"]==total
    assert r["retrieval"]["indexed_chunks"]==total
    assert r["retrieval"]["candidate_count"]==5
    assert len(r["items"])==1 and r["retrieval"]["deduplicated"]==4


def test_candidate_pool_bounded_not_just_final_top_n(client):
    for i in range(24):
        doc=create(client,document_key=f"pool-{i}",category="demo",content=f"退款政策 {i}").json()
        assert change(client,doc).status_code==200
    result=query(client,"退款政策",category="demo",top_n=1)
    assert result["retrieval"]["candidate_count"]==20
    assert result["retrieval"]["candidate_limit_per_channel"]==20
    assert len(result["items"])==1


def test_rerank_role_and_tenant_scope(client):
    other=h("admin","TENANT-OTHER")
    doc=create(client,actor=other,category="demo",content="退款秘密 uniqueother").json()
    assert change(client,doc,actor=other).status_code==200
    result=query(client,"uniqueother",category="demo")
    assert result["items"]==[] and result["context"]["items"]==[]
    r=client.get(BASE+"/search",params={"q":"uniqueother","rerank":True},headers=h("guest"))
    assert r.status_code==403

def test_offline_evidence_eval_is_independent_of_remote_configuration(monkeypatch):
    from app.eval.evidence_eval import evaluate
    from app.rag import embeddings
    def forbidden(*args,**kwargs):
        pytest.fail("offline eval must not call network")
    monkeypatch.setattr(settings,"embedding_provider","openai_compatible")
    monkeypatch.setattr(embeddings.httpx,"Client",forbidden)
    result=evaluate(3)
    assert result==evaluate(3) and result["provider"]=="mock"
    assert len(result["results"][0]["cases"])==17
    demo=result["controlled_context_example"]
    assert demo["raw_body_chars"]==1500 and demo["context_chars"]==920
    assert demo["deduplicated"]==1 and demo["overlap_removed_chars"]==80


def test_invalid_rerank_flag_rejected(client):
    response=client.get(BASE+"/search",params={"q":"退款","rerank":"not-a-bool"},headers=h())
    assert response.status_code==422
