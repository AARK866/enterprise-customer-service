"""Day 13: numeric ranking checks and authorized-corpus integration."""
from datetime import timedelta
from math import log, log1p, sqrt

import pytest

from app.db.database import execute
from app.eval.rag_eval import CASES, evaluate, summarize
from app.rag.hybrid import rank_chunks, retrieve, RRF_K
from app.rag.lexical import Corpus, K1, B
from app.rag.tokenizer import tokenize
from app.services.knowledge_service import today_utc
from test_knowledge_service import client, h, ADMIN, BASE, create, change, search


def make_rows(*bodies):
    return [{"chunk_id":f"chunk-{i}","content":body} for i,body in enumerate(bodies)]


@pytest.mark.parametrize(("text","expected"), [
    ("Ｐ２ ＶＩＰ ２４小时", ["p2","vip","24","小时"]),
    ("ＦＯＯ_bar  A  123", ["foo_bar","123"]),
    ("电子发票", ["电子","子发","发票","电子发票"]),
    ("前。后", ["前","后"]),
    ("𠀀𠀁", ["𠀀𠀁"]),
    ("请问！怎么？", []),
    ("", []),
    (" ！？…🙂 ", []),
])
def test_tokenizer(text,expected):
    assert tokenize(text)==expected


def test_no_cross_punctuation_or_latin_partial_match():
    assert tokenize("退款，申请") == ["退款","申请"]
    assert rank_chunks("pay",make_rows("payment"))==[]


def test_bm25_matches_independent_formula():
    corpus=Corpus(["apple apple banana","apple carrot","banana dragon"])
    bm25,_,details=list(corpus.score("apple banana"))[0]
    avg=7/3
    idf=log(1+(3-2+0.5)/(2+0.5))
    expected=sum(idf * tf*(1.5+1)/(tf+1.5*(1-0.75+0.75*3/avg))
                 for tf in (2,1))
    assert corpus.avgdl==pytest.approx(avg)
    assert bm25==pytest.approx(expected)
    assert sum(d["bm25_contribution"] for d in details)==pytest.approx(expected)
    assert {d["term"]:d["df"] for d in details}=={"apple":2,"banana":2}
    assert K1==1.5 and B==0.75


def test_idf_rewards_rare_term_and_handles_term_in_every_chunk():
    corpus=Corpus(["common rare","common","common"])
    assert corpus.bm25_idf("rare") > corpus.bm25_idf("common") > 0
    assert corpus.bm25_idf("common")==pytest.approx(log1p(0.5/3.5))


def test_length_normalization_and_tf_saturation():
    corpus=Corpus(["apple","apple filler filler filler","apple apple filler filler"])
    scores=[s[0] for s in corpus.score("apple")]
    assert scores[0]>scores[1]
    assert scores[2]>scores[1]
    common=Corpus(["apple","apple apple","apple apple apple apple"])
    s=[v[0] for v in common.score("apple")]
    assert s[2] < 4*s[0]  # Repetition cannot linearly inflate BM25.
    assert all(v>0 for v in s)


def test_bm25_query_repetition_is_not_multiple_evidence():
    corpus=Corpus(["apple banana","banana"])
    assert [s[0] for s in corpus.score("apple")] == [s[0] for s in corpus.score("apple apple")]


def test_tfidf_cosine_matches_independent_formula():
    corpus=Corpus(["apple banana","apple"])
    scores=list(corpus.score("banana"))
    idf_banana=1+log(3/2)
    expected=idf_banana/sqrt(1+idf_banana**2)
    assert scores[0][1]==pytest.approx(expected)
    assert scores[1][1]==0.0
    assert list(corpus.score("apple banana"))[0][1]==pytest.approx(1.0)


@pytest.mark.parametrize("mode",["hybrid","bm25","tfidf"])
def test_modes_rank_and_explain_raw_scores(mode):
    rows=make_rows("apple apple apple filler filler filler","apple banana","banana banana banana")
    hits=rank_chunks("apple",rows,mode=mode)
    assert len(hits)==2
    assert hits[0]["chunk_id"]==("chunk-1" if mode=="tfidf" else "chunk-0")
    for hit in hits:
        assert hit["ranking_mode"]==mode
        assert hit["corpus_size"]==3
        assert hit["matched_terms"]==["apple"]
        assert hit["matched_term_count"]==1
        assert hit["vector_score"]==hit["tfidf_score"]
        assert 0 < hit["tfidf_score"] <= 1
        assert hit["rrf_score"]==pytest.approx(1/(RRF_K+hit["bm25_rank"])+1/(RRF_K+hit["tfidf_rank"]))
        assert hit["rerank_score"]==hit[{"hybrid":"rrf_score","bm25":"bm25_score","tfidf":"tfidf_score"}[mode]]
    assert all("bm25_score" not in row for row in rows)


def test_equal_scores_share_rank_and_result_is_order_independent():
    rows=make_rows("apple","apple","banana")
    hits=rank_chunks("apple",rows)
    assert [r["chunk_id"] for r in hits]==["chunk-0","chunk-1"]
    assert [r["bm25_rank"] for r in hits]==[1,1]
    assert [r["tfidf_rank"] for r in hits]==[1,1]
    assert hits==rank_chunks("apple",list(reversed(rows)))


@pytest.mark.parametrize("query",["unrelated","？！","请问"])
def test_no_hits_across_all_modes(query):
    rows=make_rows("apple","发票","")
    for mode in ("hybrid","bm25","tfidf"):
        assert rank_chunks(query,rows,mode=mode)==[]


def test_empty_corpus_and_empty_passages():
    assert rank_chunks("apple",[])==[]
    assert rank_chunks("apple",make_rows("","！？"))==[]
    assert list(Corpus([""]).score("apple"))==[(0.0,0.0,[])]


def test_limit_explanation_without_changing_score():
    words=[f"word{i}" for i in range(25)]
    text=" ".join(words)
    hit=rank_chunks(text,make_rows(text))[0]
    assert hit["matched_term_count"]==25
    assert len(hit["matched_terms"])==len(hit["term_details"])==20
    assert sum(d["bm25_contribution"] for d in hit["term_details"]) < hit["bm25_score"]
    assert hit["tfidf_score"]==pytest.approx(1.0)


def test_invalid_mode_and_limit():
    with pytest.raises(ValueError,match="UNKNOWN_RETRIEVAL_MODE"):
        rank_chunks("apple",make_rows("apple"),mode="unknown")
    assert rank_chunks("apple",make_rows("apple"),top_n=0)==[]


@pytest.mark.parametrize("mode",["hybrid","bm25","tfidf"])
def test_search_api_modes_return_scores_and_faithful_chunks(client,mode):
    row=create(client,content="甲"*1050+"。发票专属 uniquefind").json()
    assert change(client,row).status_code==200
    hit=search(client,"ＵＮＩＱＵＥＦＩＮＤ",mode=mode)[0]
    assert hit["id"]==row["id"] and hit["chunk_index"]>0
    assert hit["content"]==row["content"][hit["start_offset"]:hit["end_offset"]]
    assert hit["ranking_mode"]==mode and hit["matched_terms"]==["uniquefind"]
    assert hit["term_details"][0]["df"]==1
    assert hit["bm25_score"]==pytest.approx(hit["term_details"][0]["bm25_contribution"])


def test_search_api_invalid_mode(client):
    assert client.get(BASE+"/search",params={"q":"发票","mode":"wrong"},headers=h()).status_code==422


def test_statistics_exclude_other_tenants_hidden_and_filtered_versions(client):
    actor=h("admin","TENANT-A")
    def add(key,content,**kwargs):
        return create(client,actor=actor,document_key=key,content=content,**kwargs).json()
    first=add("first","raremarker common",category="invoice",product_type="all")
    assert change(client,first,actor=actor).status_code==200
    reader=h(tenant="TENANT-A")
    filters={"category":"invoice","product_type":"electronics"}
    baseline=search(client,"raremarker",actor=reader,**filters)
    assert baseline[0]["corpus_size"]==1
    # Another tenant, a local draft, a retired version, a future active record,
    # a different category and a different product cannot affect the statistics.
    other=create(client,actor=h("admin","TENANT-B"),content="raremarker raremarker").json()
    assert change(client,other,actor=h("admin","TENANT-B")).status_code==200
    draft=add("draft","raremarker common")
    inactive=add("retired","raremarker common")
    assert change(client,inactive,actor=actor,target="inactive").status_code==200
    future=add("future","raremarker common",effective_from=(today_utc()+timedelta(days=1)).isoformat())
    execute("UPDATE knowledge SET status='active' WHERE id=?",(future["id"],))
    for key,kwargs in [("logistics",{"category":"logistics"}),("appliance",{"product_type":"appliance"})]:
        row=add(key,"raremarker common",**kwargs)
        assert change(client,row,actor=actor).status_code==200
    assert search(client,"raremarker",actor=reader,**filters)==baseline
    # A visible non-matching chunk contributes to N and avgdl, even though not returned.
    nonmatch=add("nonmatch","unrelated words")
    assert change(client,nonmatch,actor=actor).status_code==200
    hit=search(client,"raremarker",actor=reader,**filters)[0]
    assert hit["corpus_size"]==2
    assert hit["term_details"][0]["df"]==1
    assert hit["term_details"][0]["idf"]>baseline[0]["term_details"][0]["idf"]


def test_metadata_alone_not_evidence_with_domain_phrase(client):
    row=create(client,title="人工审核",keywords=["人工审核"],content="无关文字").json()
    assert change(client,row).status_code==200
    assert search(client,"人工审核",actor=h(tenant="NO-DOCS"))==[]
    assert all(hit["id"]!=row["id"] for hit in search(client,"人工审核"))


def test_benchmark_metrics_calculated_correctly():
    data=[
        {"expected":["a","b"],"retrieved":["x","b"]},
        {"expected":["c"],"retrieved":["c","x"]},
        {"expected":[],"retrieved":[]},
        {"expected":[],"retrieved":["x"]},
    ]
    metrics=summarize(data,2)
    assert metrics["hit_at_k"]==1
    assert metrics["recall_at_k"]==0.75
    assert metrics["precision_at_k"]==0.5
    assert metrics["mrr_at_k"]==0.75
    assert metrics["no_hit_accuracy"]==0.5


@pytest.mark.parametrize("mode",["hybrid","bm25","tfidf"])
def test_fixed_benchmark_reports_difficult_queries_and_empty_results(mode):
    result=evaluate(mode,3)
    assert len(result["cases"])==len(CASES)
    assert result["metrics"]["answerable_cases"]==14
    assert result["metrics"]["unanswerable_cases"]==3
    assert result["metrics"]["recall_at_k"]>=0.8
    assert result["metrics"]["no_hit_accuracy"]==1
    assert any(r["query"]=="货还没寄出想退钱" for r in result["cases"])
    assert result==evaluate(mode,3)
