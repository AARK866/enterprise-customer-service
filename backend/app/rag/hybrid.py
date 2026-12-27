"""Lightweight lexical/Jaccard RRF retrieval; not a real embedding model."""
import math
import re
from collections import Counter
from app.services.knowledge_service import visible_active_chunks


def _tokens(text):
    # Chinese paragraphs have no spaces. Bigrams give simple overlap without
    # installing a tokenizer; Latin words and numbers retain whole-token matching.
    terms = []
    for word in re.findall(r"[a-z0-9_]+|[\u3400-\u9fff]+", (text or "").lower()):
        if '\u3400' <= word[0] <= '\u9fff' and len(word) > 1:
            terms.extend(word[i:i+2] for i in range(len(word)-1))
        else:
            terms.append(word)
    return terms


def _lexical(query,text):
    q=_tokens(query); t=_tokens(text)
    if not q or not t: return 0.0
    tc=Counter(t)
    return sum((1+math.log(tc[x])) for x in q if tc[x]) / max(len(q),1)


def _vectorish(query,text):
    q=set(_tokens(query)); t=set(_tokens(text))
    return len(q&t)/max(len(q|t),1)


def retrieve(query, category=None, product_type=None, top_n=5, *, tenant_id="TENANT-DEMO"):
    rows=visible_active_chunks(tenant_id, category, product_type)
    filtered=[]
    for r in rows:
        text=r['content']  # Match body evidence, not just document metadata.
        lexical=_lexical(query,text)
        overlap=_vectorish(query,text)
        if not lexical and not overlap:
            continue  # RRF must not turn unrelated zero-score chunks into evidence.
        r['bm25_score']=round(lexical,4)
        r['vector_score']=round(overlap,4)
        filtered.append(r)
    a=sorted(filtered,key=lambda x:x['bm25_score'],reverse=True)
    b=sorted(filtered,key=lambda x:x['vector_score'],reverse=True)
    rrf={}; byid={}
    for ranker in (a,b):
        for rank,row in enumerate(ranker,1):
            rrf[row['chunk_id']]=rrf.get(row['chunk_id'],0)+1/(60+rank)
            byid[row['chunk_id']]=row
    out=[]
    for k,v in sorted(rrf.items(),key=lambda x:x[1],reverse=True):
        row=byid[k]
        row['rrf_score']=round(v,6)
        row['rerank_score']=round(v*100+row['bm25_score']*0.05+row['vector_score'],4)
        out.append(row)
    return sorted(out,key=lambda x:x['rerank_score'],reverse=True)[:top_n]
