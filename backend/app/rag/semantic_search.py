"""Authorized cached-vector retrieval and lexical fallback."""
from math import fsum
from heapq import nsmallest
from typing import Literal

from app.core.config import settings
from app.db.database import connect
from app.rag.embeddings import EmbeddingError, current_profile, embed_texts, normalized_vector
from app.rag.hybrid import MODES, RRF_K, _assign_ranks, rank_chunks
from app.rag.lexical import Corpus
from app.rag.evidence import candidate_limit, rerank_evidence, build_context
from app.services.embedding_service import cached_vectors
from app.services.knowledge_service import visible_active_chunks

SearchMode=Literal["hybrid","bm25","tfidf","semantic","semantic_hybrid"]


def _semantic_hits(query_vector,rows,vectors,threshold,limit=None):
    def qualifying():
        for row in rows:
            vector=vectors.get(row["chunk_id"])
            if vector is None or not any(vector):
                continue
            score=max(-1.0,min(1.0,fsum(a*b for a,b in zip(query_vector,vector))))
            if score>=threshold:
                yield {**row,"semantic_score":score}
    # Exact scan, bounded heap selection for enhanced mode; raw path is unchanged.
    hits=(list(qualifying()) if limit is None else
          nsmallest(limit,qualifying(),key=lambda r:(-r["semantic_score"],r["chunk_id"])))
    _assign_ranks(hits,"semantic_score","semantic_rank")
    return hits


def _merge(rows,lexical,semantic,mode,top_n,lexical_limit=None):
    by_id={row["chunk_id"]:row for row in lexical}
    semantic_by_id={row["chunk_id"]:row for row in semantic}
    # Lexical hybrid rank and dense rank are fused equally; no arbitrary scales.
    _assign_ranks(lexical,"rrf_score","lexical_rank")
    lexical_ids={row["chunk_id"] for row in lexical[:lexical_limit]}
    ids=set(semantic_by_id) if mode=="semantic" else lexical_ids|set(semantic_by_id)
    avg=lexical[0]["avg_chunk_tokens"] if lexical else Corpus(row["content"] for row in rows).avgdl
    hits=[]
    for key in ids:
        dense=semantic_by_id.get(key)
        sparse=by_id.get(key)
        row=dict(sparse or dense)
        if sparse is None:
            row.update(bm25_score=0.0,tfidf_score=0.0,vector_score=0.0,rrf_score=0.0,
                       bm25_rank=None,tfidf_rank=None,lexical_rank=None,matched_term_count=0,
                       matched_terms=[],term_details=[],corpus_size=len(rows),avg_chunk_tokens=avg)
        if dense is not None:
            row.update(semantic_score=dense["semantic_score"],semantic_rank=dense["semantic_rank"])
        else:
            row.update(semantic_score=None,semantic_rank=None)
        lr,sr=row["lexical_rank"],row["semantic_rank"]
        fusion=(1/(RRF_K+lr) if lr else 0.0)+(1/(RRF_K+sr) if sr else 0.0)
        row.update(semantic_rrf_score=fusion,ranking_mode=mode,
                   rerank_score=row["semantic_score"] if mode=="semantic" else fusion)
        hits.append(row)
    return sorted(hits,key=lambda r:(-r["rerank_score"],-(r["semantic_score"] or 0),
                                     -r["bm25_score"],r["chunk_id"]))[:top_n]


def search(query,category=None,product_type=None,top_n=5,*,tenant_id="TENANT-DEMO",mode=None,rerank=False):
    mode=mode or settings.rag_default_mode
    if mode not in (*MODES,"semantic","semantic_hybrid"):
        raise ValueError("UNKNOWN_RETRIEVAL_MODE")
    pool=candidate_limit(top_n) if rerank else top_n

    def finish(candidates):
        meta.update(rerank_enabled=rerank,candidate_limit_per_channel=pool if rerank else None)
        if rerank:
            items,stats=rerank_evidence(query,candidates,top_n,settings.rag_min_evidence_strength)
            meta.update(stats)
        else:
            items=candidates[:top_n]
            meta.update(candidate_count=len(candidates),filtered_low_relevance=0,
                        deduplicated=0,returned_chunks=len(items),min_evidence_strength=None)
        return {"items":items,"retrieval":meta,
                "context":build_context(items,settings.rag_context_chars)}

    def fallback(reason):
        meta.update(effective_mode="hybrid",fallback_reason=reason)
        return finish(rank_chunks(query,rows,pool,mode="hybrid"))

    with connect() as conn:
        conn.execute("BEGIN")
        rows=visible_active_chunks(tenant_id,category,product_type,conn=conn)
        meta={"requested_mode":mode,"effective_mode":mode,"eligible_chunks":len(rows),
              "indexed_chunks":None,"searchable_chunks":None,"provider":None,"model":None,"fallback_reason":None}
        if mode in MODES:
            return finish(rank_chunks(query,rows,pool,mode=mode))
        try:
            profile=current_profile()
            meta.update(provider=profile.provider,model=profile.model,indexed_chunks=0,searchable_chunks=0,
                        min_similarity=profile.threshold)
            if profile.provider=="disabled":
                raise EmbeddingError("EMBEDDING_DISABLED")
            vectors=cached_vectors(conn,tenant_id,rows,profile)
            meta["indexed_chunks"]=len(vectors)
            meta["searchable_chunks"]=sum(any(v) for v in vectors.values())
            if not rows or not vectors:
                raise EmbeddingError("EMBEDDING_INDEX_MISSING")
        except EmbeddingError as exc:
            return fallback(str(exc))
    # No network call while SQLite snapshot is open.
    try:
        raw=embed_texts(profile,[query])
        if len(raw)!=1:
            raise EmbeddingError("EMBEDDING_INVALID_RESPONSE")
        vector=normalized_vector(raw[0],profile.dimensions,allow_zero=profile.provider=="mock")
        if not any(vector):
            raise EmbeddingError("EMBEDDING_QUERY_UNSUPPORTED")
    except EmbeddingError as exc:
        return fallback(str(exc))
    dense=_semantic_hits(vector,rows,vectors,profile.threshold,limit=pool if rerank else None)
    lexical=rank_chunks(query,rows,len(rows),mode="hybrid")
    # Keep full sparse ranks/details, but limit candidate IDs feeding enhanced fusion.
    merged=_merge(rows,lexical,dense,mode,pool*2 if rerank else top_n,
                  lexical_limit=pool if rerank else None)
    return finish(merged)


def retrieve(query,category=None,product_type=None,top_n=5,*,tenant_id="TENANT-DEMO",mode=None,rerank=False):
    return search(query,category,product_type,top_n,tenant_id=tenant_id,mode=mode,rerank=rerank)["items"]
