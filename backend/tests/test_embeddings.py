"""Day 14: provider validation, transactional cache, vector search and fallback."""
import json
from math import hypot
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.db.database import execute, fetch_all
from app.main import app
from app.rag import embeddings as provider
from app.rag.embeddings import EmbeddingError, current_profile, embed_texts, normalized_vector
from app.services import embedding_service as store
from app.workflow.service_graph import _node_knowledge
from test_knowledge_service import client, h, ADMIN, BASE, create, change, search


@pytest.fixture(autouse=True)
def local_settings(monkeypatch):
    for key,value in {"embedding_provider":"mock","embedding_model":"mock-concepts-v1",
        "embedding_dimensions":32,"embedding_base_url":"","embedding_api_key":"",
        "embedding_min_similarity":0.55,"rag_default_mode":"hybrid"}.items():
        monkeypatch.setattr(settings,key,value)


def ep(knowledge_id):
    return f"{BASE}/{knowledge_id}/embeddings"


def build(client,knowledge_id,actor=ADMIN,**kwargs):
    return client.post(ep(knowledge_id),json={"reason":"测试向量构建",**kwargs},headers=actor)


def status(client,knowledge_id,actor=ADMIN):
    return client.get(ep(knowledge_id),headers=actor)


def query(client,q,mode="semantic_hybrid",actor=None,**params):
    response=client.get(BASE+"/search",params={"q":q,"mode":mode,**params},headers=actor or h())
    assert response.status_code==200,response.text
    return response.json()


def remote(monkeypatch):
    monkeypatch.setattr(settings,"embedding_provider","openai_compatible")
    monkeypatch.setattr(settings,"embedding_model","test-model")
    monkeypatch.setattr(settings,"embedding_base_url","https://embedding.example.test/v1")
    monkeypatch.setattr(settings,"embedding_api_key","private-test-key")
    monkeypatch.setattr(settings,"embedding_dimensions",3)


def transport(monkeypatch,handler):
    original=httpx.Client
    monkeypatch.setattr(provider.httpx,"Client",lambda **kwargs:original(transport=httpx.MockTransport(handler),**kwargs))


def test_mock_vectors_deterministic_and_paraphrase():
    profile=current_profile()
    a,b,c,d=embed_texts(profile,["未发货可申请退款","货还没寄出想退钱","企业抬头需填写税号","天文"])
    assert a==b and a!=c and not any(d)
    assert hypot(*a)==pytest.approx(1)
    assert profile.key==current_profile().key
    assert embed_texts(profile,["未发货可申请退款"])[0]==a


@pytest.mark.parametrize("values",[[1,2],[1,float("nan"),1],[1,float("inf"),1],[True,1,1],["1",2,3],[0,0,0],[10**1000,1,1]])
def test_invalid_vector(values):
    with pytest.raises(EmbeddingError,match="EMBEDDING_INVALID_RESPONSE"):
        normalized_vector(values,3)


def test_zero_mock_normalization_and_scaled_vector():
    assert normalized_vector([0,0,0],3,allow_zero=True)==[0,0,0]
    assert normalized_vector([3,4,0],3)==pytest.approx([.6,.8,0])


@pytest.mark.parametrize("url",["http://remote.example/v1","https://user:pass@example.test/v1","https://example.test/v1?secret=x","https://example.test/v1#frag","https://example.test:bad/v1"])
def test_remote_config_requires_safe_endpoint(monkeypatch,url):
    remote(monkeypatch)
    monkeypatch.setattr(settings,"embedding_base_url",url)
    with pytest.raises(EmbeddingError,match="EMBEDDING_CONFIG_INVALID"):
        current_profile()


def test_http_loopback_allowed_and_remote_key_required(monkeypatch):
    remote(monkeypatch)
    monkeypatch.setattr(settings,"embedding_api_key","")
    with pytest.raises(EmbeddingError,match="EMBEDDING_CONFIG_INVALID"):
        current_profile()
    monkeypatch.setattr(settings,"embedding_base_url","http://127.0.0.1:11434/v1/")
    assert current_profile().endpoint=="http://127.0.0.1:11434/v1/embeddings"


def test_external_batch_protocol_and_response_order(monkeypatch):
    remote(monkeypatch)
    calls=[]
    def handler(request):
        payload=json.loads(request.content)
        calls.append(payload)
        assert str(request.url)=="https://embedding.example.test/v1/embeddings"
        assert request.headers["Authorization"]=="Bearer private-test-key"
        assert payload["model"]=="test-model"
        return httpx.Response(200,json={"data":[{"index":i,"embedding":[int(v)+1,1,0]}
                    for i,v in reversed(list(enumerate(payload["input"])))]})
    transport(monkeypatch,handler)
    vectors=embed_texts(current_profile(),[str(i) for i in range(18)])
    assert [len(c["input"]) for c in calls]==[16,2]
    assert vectors[0]==pytest.approx(normalized_vector([1,1,0],3))
    assert vectors[17]==pytest.approx(normalized_vector([18,1,0],3))
    assert "private-test-key" not in repr(current_profile())


@pytest.mark.parametrize("data",[
    [],[{"index":0,"embedding":[1,0,0]},{"index":0,"embedding":[1,0,0]}],
    [{"index":True,"embedding":[1,0,0]}],[{"index":0,"embedding":[1,0]}],
    [{"index":0,"embedding":[0,0,0]}],None,
])
def test_invalid_external_response(monkeypatch,data):
    remote(monkeypatch)
    transport(monkeypatch,lambda _:httpx.Response(200,json={"data":data}))
    with pytest.raises(EmbeddingError,match="EMBEDDING_INVALID_RESPONSE"):
        embed_texts(current_profile(),["x"])


def test_external_error_redacts_upstream_body(monkeypatch):
    remote(monkeypatch)
    transport(monkeypatch,lambda _:httpx.Response(503,text="private-test-key secret body"))
    with pytest.raises(EmbeddingError) as exc:
        embed_texts(current_profile(),["private query"])
    assert str(exc.value)=="EMBEDDING_PROVIDER_UNAVAILABLE"


def test_build_cache_idempotence_and_force(client):
    row=create(client,content="未发货可退款。"+"甲"*1100).json()
    assert status(client,row["id"]).json()["status"]=="missing"
    result=build(client,row["id"]).json()
    assert result["status"]=="ready" and result["built_chunks"]==row["chunk_count"]
    assert result["indexed_chunks"]==row["chunk_count"]
    assert result["searchable_chunks"]<result["indexed_chunks"]  # Unknown mock concepts are zero.
    records=fetch_all("SELECT * FROM knowledge_embeddings ORDER BY chunk_id")
    assert all(r["dimensions"]==32 and len(json.loads(r["vector_json"]))==32 for r in records)
    assert "vector_json" not in json.dumps(result)
    assert build(client,row["id"]).json()["built_chunks"]==0
    assert records==fetch_all("SELECT * FROM knowledge_embeddings ORDER BY chunk_id")
    assert build(client,row["id"],force=True).json()["built_chunks"]==row["chunk_count"]
    assert len(fetch_all("SELECT * FROM audit_logs WHERE action='knowledge_embeddings_built'"))==2


def test_semantic_only_and_fusion_find_no_lexical_overlap(client):
    row=create(client,content="未发货订单可申请退款。",category="refund").json()
    assert change(client,row).status_code==200
    # Day 13 lexical methods do not match this paraphrase.
    assert search(client,"货还没寄出想退钱",category="refund")==[]
    before=query(client,"货还没寄出想退钱",category="refund")
    assert before["retrieval"]["fallback_reason"]=="EMBEDDING_INDEX_MISSING" and before["items"]==[]
    assert build(client,row["id"]).status_code==200
    for mode in ("semantic","semantic_hybrid"):
        result=query(client,"货还没寄出想退钱",mode,category="refund")
        hit=result["items"][0]
        assert hit["id"]==row["id"] and hit["content"]==row["content"]
        assert hit["semantic_score"]==pytest.approx(1)
        assert hit["matched_terms"]==[] and hit["bm25_rank"] is None
        assert hit["semantic_rank"]==1 and hit["lexical_rank"] is None
        assert hit["semantic_rrf_score"]==pytest.approx(1/61)
        assert result["retrieval"]["effective_mode"]==mode
        assert result["retrieval"]["indexed_chunks"]==1
    both=query(client,"未发货退款",category="refund")["items"][0]
    assert both["semantic_rank"]==1 and both["lexical_rank"]==1
    assert both["semantic_rrf_score"]==pytest.approx(2/61)
    assert query(client,"天文望远镜",category="refund")["items"]==[]


@pytest.mark.parametrize("role",["customer","agent","refund_specialist","service_manager","guest"])
def test_nonadmin_cannot_build(client,role):
    row=create(client).json()
    assert build(client,row["id"],h(role)).status_code==403


def test_status_visibility_and_cross_tenant_cache(client):
    owner=h("admin","TENANT-B")
    row=create(client,actor=owner,content="未发货订单可申请退款。",category="refund").json()
    assert build(client,row["id"],owner).status_code==200
    assert build(client,row["id"]).status_code==404
    assert status(client,row["id"]).status_code==404
    assert status(client,row["id"],h(tenant="TENANT-B")).status_code==404
    assert status(client,row["id"],h("agent","TENANT-B")).status_code==200
    assert change(client,row,actor=owner).status_code==200
    assert status(client,row["id"],h(tenant="TENANT-B")).status_code==200
    assert query(client,"货还没寄出想退钱",actor=h())["items"]==[]
    result=query(client,"货还没寄出想退钱",actor=h(tenant="TENANT-B"))
    assert result["items"][0]["id"]==row["id"]
    assert result["retrieval"]["eligible_chunks"]==1
    assert change(client,row,expected="active",target="inactive",actor=owner).status_code==200
    assert query(client,"货还没寄出想退钱",actor=h(tenant="TENANT-B"))["items"]==[]
    assert status(client,row["id"],h(tenant="TENANT-B")).status_code==404
    assert len(fetch_all("SELECT * FROM knowledge_embeddings"))==1


def test_profile_change_invalidates_current_cache(client,monkeypatch):
    row=create(client).json()
    build(client,row["id"])
    old=current_profile().key
    monkeypatch.setattr(settings,"embedding_dimensions",64)
    assert current_profile().key!=old
    assert status(client,row["id"]).json()["status"]=="missing"
    assert build(client,row["id"]).json()["dimensions"]==64
    assert len(fetch_all("SELECT * FROM knowledge_embeddings"))==2


def test_chunk_rebuild_invalidates_cache_and_stale_digest_not_used(client):
    row=create(client,content="未发货可申请退款。").json()
    build(client,row["id"])
    execute("UPDATE knowledge_embeddings SET chunk_sha256='stale'")
    assert status(client,row["id"]).json()["status"]=="missing"
    assert build(client,row["id"]).json()["built_chunks"]==1
    execute("UPDATE knowledge_chunks SET content='bad' WHERE knowledge_id=?",(row["id"],))
    assert status(client,row["id"]).json()["status"]=="missing"
    assert build(client,row["id"]).json()["detail"]=="KNOWLEDGE_CHUNKS_NOT_READY"
    r=client.post(f"{BASE}/{row['id']}/reindex",json={"reason":"修复"},headers=ADMIN)
    assert r.status_code==200
    assert fetch_all("SELECT * FROM knowledge_embeddings")==[]


def test_cache_invalid_json_or_dimension_is_repaired(client):
    row=create(client).json()
    build(client,row["id"])
    execute("UPDATE knowledge_embeddings SET vector_json='not json'")
    assert status(client,row["id"]).json()["status"]=="missing"
    assert build(client,row["id"]).json()["built_chunks"]==1
    execute("UPDATE knowledge_embeddings SET dimensions=31")
    assert status(client,row["id"]).json()["status"]=="missing"


def test_partial_coverage_and_filter(client):
    first=create(client,content="未发货可退款。",category="refund",product_type="electronics").json()
    second=create(client,document_key="other",content="未发货可退款。",category="refund",product_type="electronics").json()
    third=create(client,document_key="third",content="未发货可退款。",category="refund",product_type="appliance").json()
    for row in [first,second,third]:
        assert change(client,row).status_code==200
    build(client,first["id"]);build(client,third["id"])
    r=query(client,"货还没寄出想退钱",mode="semantic",category="refund",product_type="electronics")
    assert {x["id"] for x in r["items"]}=={first["id"]}
    assert r["retrieval"]["indexed_chunks"]==1
    assert r["retrieval"]["eligible_chunks"]==3  # Includes original seeded policy.


def test_external_confirmation_atomic_failure_and_no_secret(client,monkeypatch):
    row=create(client,content="退款。"+"甲"*1000).json()
    remote(monkeypatch)
    def forbidden(*args,**kwargs):
        pytest.fail("provider must not be called without confirmation")
    monkeypatch.setattr(store,"embed_texts",forbidden)
    assert build(client,row["id"]).json()["detail"]=="EMBEDDING_EXTERNAL_CONFIRMATION_REQUIRED"
    def failure(*args,**kwargs):
        raise EmbeddingError("EMBEDDING_PROVIDER_UNAVAILABLE")
    monkeypatch.setattr(store,"embed_texts",failure)
    r=build(client,row["id"],confirm_external=True)
    assert r.status_code==503
    assert r.json()["detail"]=="EMBEDDING_PROVIDER_UNAVAILABLE"
    assert fetch_all("SELECT * FROM knowledge_embeddings")==[]


def test_source_changes_during_build_are_rejected(client,monkeypatch):
    row=create(client,content="退款。").json()
    original=store.embed_texts
    def source_changed(profile,texts):
        execute("UPDATE knowledge_chunks SET content='other' WHERE knowledge_id=?",(row["id"],))
        return original(profile,texts)
    monkeypatch.setattr(store,"embed_texts",source_changed)
    assert build(client,row["id"]).json()["detail"]=="EMBEDDING_SOURCE_CHANGED"
    assert fetch_all("SELECT * FROM knowledge_embeddings")==[]


def test_audit_failure_rolls_back_cache(client):
    row=create(client,content="退款。").json()
    execute("""CREATE TRIGGER reject_embedding_audit BEFORE INSERT ON audit_logs
        WHEN NEW.action='knowledge_embeddings_built' BEGIN SELECT RAISE(ABORT,'test failure'); END""")
    failing=TestClient(app,raise_server_exceptions=False)
    assert build(failing,row["id"]).status_code==500
    assert fetch_all("SELECT * FROM knowledge_embeddings")==[]


def test_concurrent_build_is_idempotent(client):
    row=create(client,content="退款。").json()
    with ThreadPoolExecutor(max_workers=4) as pool:
        results=list(pool.map(lambda _:build(client,row["id"]).json(),range(4)))
    assert sum(r["built_chunks"] for r in results)==1
    assert len(fetch_all("SELECT * FROM knowledge_embeddings"))==1
    assert len(fetch_all("SELECT * FROM audit_logs WHERE action='knowledge_embeddings_built'"))==1


def test_external_query_sends_only_query_and_falls_back_on_failure(client,monkeypatch):
    remote(monkeypatch)
    row=create(client,content="未发货可退款。",category="refund").json()
    assert change(client,row).status_code==200
    calls=[]
    def handler(request):
        body=json.loads(request.content)
        calls.append(body["input"])
        if len(calls)==1:
            return httpx.Response(200,json={"data":[{"index":0,"embedding":[1,0,0]}]})
        return httpx.Response(503,text="sensitive body")
    transport(monkeypatch,handler)
    assert build(client,row["id"],confirm_external=True).status_code==200
    result=query(client,"未发货退款",category="refund")
    assert result["retrieval"]["fallback_reason"]=="EMBEDDING_PROVIDER_UNAVAILABLE"
    assert result["retrieval"]["effective_mode"]=="hybrid"
    assert result["items"]
    assert calls==[["未发货可退款。"],["未发货退款"]]
    assert "sensitive body" not in json.dumps(result)


def test_disabled_and_invalid_configuration_fallback(client,monkeypatch):
    monkeypatch.setattr(settings,"embedding_provider","disabled")
    r=query(client,"电子发票")
    assert r["retrieval"]["fallback_reason"]=="EMBEDDING_DISABLED" and r["items"]
    assert build(client,"KB-INVOICE-V1").status_code==503
    assert status(client,"KB-INVOICE-V1").json()["status"]=="disabled"
    remote(monkeypatch)
    monkeypatch.setattr(settings,"embedding_base_url","http://invalid.example")
    assert query(client,"电子发票")["retrieval"]["fallback_reason"]=="EMBEDDING_CONFIG_INVALID"


def test_faq_and_workflow_opt_in_default_and_citations(client,monkeypatch):
    monkeypatch.setattr(settings,"rag_default_mode","semantic_hybrid")
    assert build(client,"KB-INVOICE-V1").status_code==200
    result=client.post("/api/v1/chat",headers=h(),json={"message":"电子发票怎么开？"}).json()
    assert result["retrieval"]["effective_mode"]=="semantic_hybrid"
    assert result["citations"][0]["id"]=="KB-INVOICE-V1"
    assert result["answer"]
    assert build(client,"KB-REFUND-V3").status_code==200
    state=_node_knowledge({"intent":"refund","message":"未发货退款","tenant_id":"TENANT-DEMO",
                          "order":{"product_type":"electronics"}})
    assert state["retrieval"]["effective_mode"]=="semantic_hybrid"
    assert state["knowledge"][0]["id"]=="KB-REFUND-V3"


def test_blank_reason_and_unknown_mode(client):
    assert build(client,"KB-INVOICE-V1",reason=" ").status_code==422
    assert client.get(BASE+"/search",headers=h(),params={"q":"退款","mode":"wrong"}).status_code==422


def test_external_real_adapter_mock_transport_can_rank_semantic_only(client,monkeypatch):
    remote(monkeypatch)
    row=create(client,content="源资料 provenance",category="invoice").json()
    assert change(client,row).status_code==200
    def handler(request):
        body=json.loads(request.content)
        return httpx.Response(200,json={"data":[{"index":i,"embedding":[1,2,0]}
                             for i,_ in enumerate(body["input"])]})
    transport(monkeypatch,handler)
    assert build(client,row["id"],confirm_external=True).status_code==200
    result=query(client,"otherphrase",mode="semantic",category="invoice")
    assert result["items"][0]["id"]==row["id"]
    assert result["items"][0]["semantic_score"]==pytest.approx(1)
    assert result["items"][0]["matched_terms"]==[]
    assert result["retrieval"]["provider"]=="openai_compatible"


def test_failed_force_does_not_destroy_existing_cache(client,monkeypatch):
    row=create(client,content="退款。").json()
    assert build(client,row["id"]).status_code==200
    previous=fetch_all("SELECT * FROM knowledge_embeddings")
    def failure(*args,**kwargs):
        raise EmbeddingError("EMBEDDING_PROVIDER_UNAVAILABLE")
    monkeypatch.setattr(store,"embed_texts",failure)
    assert build(client,row["id"],force=True).status_code==503
    assert fetch_all("SELECT * FROM knowledge_embeddings")==previous


def test_profile_identity_excludes_api_key_but_includes_model_and_endpoint(monkeypatch):
    remote(monkeypatch)
    key=current_profile().key
    monkeypatch.setattr(settings,"embedding_api_key","rotated-secret")
    assert current_profile().key==key
    monkeypatch.setattr(settings,"embedding_model","another-model")
    assert current_profile().key!=key
    monkeypatch.setattr(settings,"embedding_model","test-model")
    monkeypatch.setattr(settings,"embedding_base_url","https://other.example.test/v1")
    assert current_profile().key!=key


def test_offline_semantic_evaluation_is_reproducible_even_with_remote_config(monkeypatch):
    from app.eval.semantic_eval import evaluate
    remote(monkeypatch)
    def forbidden(*args,**kwargs):
        pytest.fail("offline evaluation must not contact external API")
    monkeypatch.setattr(provider.httpx,"Client",forbidden)
    result=evaluate(3)
    assert result==evaluate(3)
    assert result["provider"]=="mock"
    by_mode={r["mode"]:r for r in result["results"]}
    assert by_mode["semantic_hybrid"]["metrics"]["recall_at_k"]>=by_mode["hybrid"]["metrics"]["recall_at_k"]
    assert len(by_mode["semantic_hybrid"]["cases"])==17
