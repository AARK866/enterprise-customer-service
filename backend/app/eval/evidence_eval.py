"""Offline Day 15 ranking comparison and controlled context-packing example."""
import argparse
import json

from app.eval.rag_eval import CASES, PASSAGES, summarize
from app.rag.embeddings import Profile, embed_texts
from app.rag.evidence import build_context, candidate_limit, rerank_evidence
from app.rag.hybrid import rank_chunks
from app.rag.semantic_search import _merge, _semantic_hits


def _row(key,content,document_id=None,start=0):
    return {"id":document_id or key,"document_key":document_id or key,"title":key,
            "version":"v1","effective_from":"2025-01-01","chunk_id":key,"chunk_index":0,
            "start_offset":start,"end_offset":start+len(content),"content":content}


def evaluate(top_k=3):
    if not 1<=top_k<=20:
        raise ValueError("top_k must be between 1 and 20")
    # Deliberately use local deterministic mock, regardless of actual configuration.
    profile=Profile("mock","mock-concepts-v1",32,threshold=.55)
    rows=[_row(key,body) for key,body in PASSAGES]
    vectors=dict(zip((r["chunk_id"] for r in rows),embed_texts(profile,[r["content"] for r in rows])))
    raw_results,enhanced_results=[],[]
    pool=candidate_limit(top_k)
    for query,gold in CASES:
        lexical=rank_chunks(query,rows,len(rows))
        vector=embed_texts(profile,[query])[0]
        if any(vector):
            dense=_semantic_hits(vector,rows,vectors,profile.threshold)
            raw=_merge(rows,lexical,dense,"semantic_hybrid",top_k)
            bounded=_semantic_hits(vector,rows,vectors,profile.threshold,limit=pool)
            candidates=_merge(rows,lexical,bounded,"semantic_hybrid",pool*2,lexical_limit=pool)
        else:
            raw=lexical[:top_k]
            candidates=lexical[:pool]
        enhanced,_=rerank_evidence(query,candidates,top_k,.20)
        for result,hits in ((raw_results,raw),(enhanced_results,enhanced)):
            result.append({"query":query,"expected":list(gold),"retrieved":[r["chunk_id"] for r in hits]})
    # Independent controlled overlap example: two original spans and one exact duplicate.
    sample=("退款政策"+"甲"*95+"。"+"未发货"+"乙"*96)*6
    example=[{**_row("a",sample[:500],"demo-v1",0),"rerank_score":1.0},
             {**_row("b",sample[420:920],"demo-v1",420),"rerank_score":.98},
             {**_row("c",sample[:500],"copy-v1",0),"rerank_score":.96}]
    selected,stats=rerank_evidence("退款政策",example,3,.20)
    context=build_context(selected,1200)
    return {"provider":"mock","top_k":top_k,
            "results":[{"mode":"raw_semantic_hybrid","metrics":summarize(raw_results,top_k),"cases":raw_results},
                       {"mode":"reranked_semantic_hybrid","metrics":summarize(enhanced_results,top_k),"cases":enhanced_results}],
            "controlled_context_example":{"raw_chunks":len(example),"raw_body_chars":sum(len(r["content"]) for r in example),
                                          "deduplicated":stats["deduplicated"],"selected_chunks":len(selected),
                                          "context_chars":context["used_chars"],"overlap_removed_chars":context["overlap_removed_chars"],
                                          "budget_chars":context["budget_chars"]}}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--top-k",type=int,choices=range(1,21),default=3,metavar="1-20")
    args=parser.parse_args()
    print(json.dumps(evaluate(args.top_k),ensure_ascii=False,indent=2))


if __name__=="__main__":
    main()
