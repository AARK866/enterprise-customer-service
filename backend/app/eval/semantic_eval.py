"""Compare lexical and local concept-vector retrieval on Day 13's fixed corpus."""
import argparse
import json

from app.eval.rag_eval import CASES, PASSAGES, summarize
from app.rag.embeddings import Profile, embed_texts
from app.rag.hybrid import rank_chunks
from app.rag.semantic_search import _merge, _semantic_hits


def evaluate(top_k=3):
    if not 1<=top_k<=20:
        raise ValueError("top_k must be between 1 and 20")
    # Always use the local mock here: this offline evaluation never calls a
    # configured external model and never reads or modifies the user's DB.
    profile=Profile("mock","mock-concepts-v1",32,threshold=0.55)
    rows=[{"chunk_id":key,"content":text} for key,text in PASSAGES]
    vectors=dict(zip((r["chunk_id"] for r in rows),embed_texts(profile,[r["content"] for r in rows])))
    results={mode:[] for mode in ("hybrid","semantic","semantic_hybrid")}
    for query,gold in CASES:
        lexical=rank_chunks(query,rows,len(rows))
        qvec=embed_texts(profile,[query])[0]
        dense=_semantic_hits(qvec,rows,vectors,profile.threshold)
        for mode in results:
            # Same unsupported-query fallback as runtime.
            if mode=="hybrid" or not any(qvec):
                hits=lexical[:top_k]
            else:
                hits=_merge(rows,lexical,dense,mode,top_k)
            results[mode].append({"query":query,"expected":list(gold),
                                  "retrieved":[r["chunk_id"] for r in hits]})
    return {"provider":"mock","note":"Fixed concept vectors, not a trained embedding model.",
            "top_k":top_k,"results":[{"mode":mode,"metrics":summarize(cases,top_k),"cases":cases}
                                      for mode,cases in results.items()]}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--top-k",type=int,choices=range(1,21),default=3,metavar="1-20")
    args=parser.parse_args()
    print(json.dumps(evaluate(args.top_k),ensure_ascii=False,indent=2))


if __name__=="__main__":
    main()
