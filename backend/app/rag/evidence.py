"""Transparent second-stage evidence ranking, deduplication and bounded context."""
from unicodedata import normalize

from app.rag.tokenizer import tokenize

# Candidate bounds are independent of corpus size. Do not claim approximate ANN.
MAX_CANDIDATES_PER_CHANNEL = 100
MIN_CANDIDATES_PER_CHANNEL = 20
CANDIDATE_MULTIPLIER = 5
OVERLAP_RATIO = 0.65
MAX_CONTEXT_SOURCES = 4


def candidate_limit(top_n):
    return min(MAX_CANDIDATES_PER_CHANNEL,max(MIN_CANDIDATES_PER_CHANNEL,top_n*CANDIDATE_MULTIPLIER))


def _normalized(text):
    return " ".join(normalize("NFKC",text or "").casefold().split())


def _span(row):
    a,b=row.get("start_offset"),row.get("end_offset")
    if (type(a) is int and type(b) is int and 0<=a<b
            and b-a==len(row.get("content",""))):
        return a,b
    return None


def _overlapping_version(a,b):
    if not a.get("id") or a.get("id")!=b.get("id"):
        return False
    sa,sb=_span(a),_span(b)
    if not sa or not sb:
        return False
    common=max(0,min(sa[1],sb[1])-max(sa[0],sb[0]))
    return common/min(sa[1]-sa[0],sb[1]-sb[0])>=OVERLAP_RATIO


def rerank_evidence(query,candidates,top_n,min_strength=0.20):
    """Reorder authorized candidates; never manufacture evidence outside them."""
    terms=set(tokenize(query))
    phrase=_normalized(query).strip("。！？!?.,，；;：: ")
    maximum=max((r["rerank_score"] for r in candidates),default=0.0)
    scored=[]
    filtered=0
    for rank,row in enumerate(candidates,1):
        coverage=len(terms & set(tokenize(row["content"])))/len(terms) if terms else 0.0
        dense=max(0.0,row.get("semantic_score") or 0.0)
        exact=bool(len(phrase)>=3 and phrase in _normalized(row["content"]))
        strength=max(coverage,dense,1.0 if exact else 0.0)
        if strength<min_strength:
            filtered+=1
            continue
        prior=row["rerank_score"]/maximum if maximum>0 else 0.0
        score=0.60*prior+0.30*max(coverage,dense)+0.10*float(exact)
        scored.append({**row,"initial_rank":rank,"initial_score":row["rerank_score"],
                       "query_coverage":coverage,"phrase_match":exact,
                       "evidence_strength":strength,"evidence_score":score})
    ordered=sorted(scored,key=lambda r:(-r["evidence_score"],r["initial_rank"],r["chunk_id"]))
    unique=[]
    fingerprints=set()
    duplicates=0
    for row in ordered:
        fingerprint=_normalized(row["content"])
        if fingerprint in fingerprints or any(_overlapping_version(row,accepted) for accepted in unique):
            duplicates+=1
            continue
        fingerprints.add(fingerprint)
        unique.append(row)
    items=[{**row,"evidence_rank":i} for i,row in enumerate(unique[:top_n],1)]
    return items,{"candidate_count":len(candidates),"filtered_low_relevance":filtered,
                  "deduplicated":duplicates,"returned_chunks":len(items),
                  "min_evidence_strength":min_strength}


def _uncovered(start,end,covered):
    """Subtract accepted ranges, preserving exact Unicode offsets."""
    pending=[(start,end)]
    for left,right in covered:
        new=[]
        for a,b in pending:
            if right<=a or left>=b:
                new.append((a,b))
            else:
                if a<left:
                    new.append((a,left))
                if right<b:
                    new.append((right,b))
        pending=new
    return pending


def build_context(rows,budget_chars=1200,max_sources=MAX_CONTEXT_SOURCES):
    """Pack ranked, citation-preserving fragments without arbitrary truncation.

    Only body characters count toward the budget; JSON metadata and other
    workflow fields are not token-budgeted. Each source is used atomically,
    or skipped if its entire uncovered body would not fit.
    """
    used=removed=source_count=omitted=budget_skipped=0
    items=[]
    covered={}
    fingerprints=set()
    for row in rows:
        span=_span(row)
        doc_id=row.get("id")
        if (not span or not doc_id or not row.get("chunk_id") or source_count>=max_sources):
            omitted+=1
            continue
        fingerprint=_normalized(row["content"])
        if fingerprint in fingerprints:
            omitted+=1
            removed+=len(row["content"])
            continue
        start,end=span
        parts=_uncovered(start,end,covered.get(doc_id,[]))
        cost=sum(b-a for a,b in parts)
        if not cost:
            omitted+=1
            removed+=end-start
            continue
        if used+cost>budget_chars:
            omitted+=1
            budget_skipped+=1
            continue
        for a,b in parts:
            items.append({key:row.get(key) for key in
                          ("id","document_key","title","version","effective_from","chunk_id","chunk_index")})
            items[-1].update(start_offset=a,end_offset=b,content=row["content"][a-start:b-start])
        covered.setdefault(doc_id,[]).append((start,end))
        fingerprints.add(fingerprint)
        used+=cost
        removed+=end-start-cost
        source_count+=1
    return {"items":items,"budget_chars":budget_chars,"used_chars":used,
            "source_chunks":source_count,"fragment_count":len(items),
            "overlap_removed_chars":removed,"omitted_chunks":omitted,
            "budget_skipped_chunks":budget_skipped,"max_source_chunks":max_sources}
