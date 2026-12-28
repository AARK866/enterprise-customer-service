"""Chunk-level BM25 + sparse TF-IDF cosine with reciprocal-rank fusion."""
from typing import Literal

from app.rag.lexical import Corpus
from app.services.knowledge_service import visible_active_chunks

Mode = Literal["hybrid", "bm25", "tfidf"]
MODES = ("hybrid", "bm25", "tfidf")
RRF_K = 60
EXPLANATION_LIMIT = 20


def _assign_ranks(rows, score_key, rank_key):
    """Competition ranks: equal scores share the same rank."""
    previous, rank = None, 0
    for i, row in enumerate(sorted(rows, key=lambda r: (-r[score_key], r["chunk_id"])), 1):
        score = row[score_key]
        if previous != score:
            rank = i
        row[rank_key] = rank
        previous = score


def rank_chunks(query, rows, top_n=5, *, mode: Mode = "hybrid"):
    """Pure ranking of already-authorized chunks; never reads document metadata."""
    if mode not in MODES:
        raise ValueError("UNKNOWN_RETRIEVAL_MODE")
    if top_n <= 0 or not rows:
        return []
    corpus = Corpus(row["content"] for row in rows)
    hits = []
    for row, (bm25, cosine, details) in zip(rows, corpus.score(query)):
        if not details:
            continue  # Do not turn zero body overlap into evidence via RRF.
        ordered = sorted(details, key=lambda d: (-d["bm25_contribution"], d["term"]))
        hits.append({
            **row,
            "bm25_score": bm25,
            "tfidf_score": cosine,
            "vector_score": cosine,  # Compatibility alias; not a dense embedding.
            "matched_term_count": len(details),
            "matched_terms": [d["term"] for d in ordered[:EXPLANATION_LIMIT]],
            "term_details": ordered[:EXPLANATION_LIMIT],
            "corpus_size": corpus.size,
            "avg_chunk_tokens": corpus.avgdl,
            "ranking_mode": mode,
        })
    _assign_ranks(hits, "bm25_score", "bm25_rank")
    _assign_ranks(hits, "tfidf_score", "tfidf_rank")
    for row in hits:
        row["rrf_score"] = 1/(RRF_K+row["bm25_rank"]) + 1/(RRF_K+row["tfidf_rank"])
        row["rerank_score"] = row[{"hybrid":"rrf_score","bm25":"bm25_score","tfidf":"tfidf_score"}[mode]]

    # Use raw floats for all ranking, and stable ID as the last tie-break.
    return sorted(hits, key=lambda r: (-r["rerank_score"], -r["bm25_score"],
                                        -r["tfidf_score"], r["chunk_id"]))[:top_n]


def retrieve(query, category=None, product_type=None, top_n=5, *,
             tenant_id="TENANT-DEMO", mode: Mode = "hybrid"):
    rows = visible_active_chunks(tenant_id, category, product_type)
    return rank_chunks(query, rows, top_n, mode=mode)
