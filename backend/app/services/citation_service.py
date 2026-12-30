"""Revalidate exact, tenant-scoped excerpts against immutable knowledge versions."""
from hashlib import sha256

from app.db.database import connect
from app.services.knowledge_service import READ_ALL_ROLES, is_effective, require_read

CITATION_FIELDS = ("id","document_key","title","version","effective_from",
                   "chunk_id","chunk_index","start_offset","end_offset")


def _digest(text):
    return sha256(text.encode("utf-8")).hexdigest()


def _excerpt(conn,ctx,knowledge_id,chunk_id,start,end,*,active_only):
    if type(start) is not int or type(end) is not int or not 0<=start<end:
        raise LookupError("CITATION_NOT_FOUND")
    row=conn.execute("""SELECT k.id,k.document_key,k.title,k.version,k.effective_from,k.status,
               k.content AS doc_content,k.content_sha256 AS doc_sha,
               c.id AS chunk_id,c.chunk_index,c.start_offset AS chunk_start,
               c.end_offset AS chunk_end,c.content AS chunk_content,c.content_sha256 AS chunk_sha
        FROM knowledge k JOIN knowledge_chunks c ON c.knowledge_id=k.id
        WHERE k.tenant_id=? AND k.id=? AND c.id=?""",(ctx.tenant_id,knowledge_id,chunk_id)).fetchone()
    if row is None or ((active_only or ctx.role not in READ_ALL_ROLES) and
                      (row["status"]!="active" or not is_effective(row))):
        raise LookupError("CITATION_NOT_FOUND")
    a,b=row["chunk_start"],row["chunk_end"]
    doc,chunk=row["doc_content"],row["chunk_content"]
    if (not isinstance(doc,str) or not isinstance(chunk,str) or
        not 0<=a<=start<end<=b<=len(doc) or
        doc[a:b]!=chunk or _digest(doc)!=row["doc_sha"] or _digest(chunk)!=row["chunk_sha"]):
        raise LookupError("CITATION_NOT_FOUND")
    citation={key:row[key] for key in CITATION_FIELDS if key not in ("start_offset","end_offset")}
    citation.update(start_offset=start,end_offset=end)
    return {**citation,"content":doc[start:end]}


def citation_source(ctx,knowledge_id,chunk_id,start_offset,end_offset):
    """Customer can resolve effective material; authorized staff can view history."""
    require_read(ctx)
    with connect() as conn:
        conn.execute("BEGIN")
        return _excerpt(conn,ctx,knowledge_id,chunk_id,start_offset,end_offset,active_only=False)


def verify_fragments(ctx,fragments):
    """One read snapshot; skip missing, changed or no-longer-published sources."""
    require_read(ctx)
    verified=[]
    with connect() as conn:
        conn.execute("BEGIN")
        for fragment in fragments:
            try:
                source=_excerpt(conn,ctx,fragment["id"],fragment["chunk_id"],
                                fragment["start_offset"],fragment["end_offset"],active_only=True)
            except (LookupError,KeyError,TypeError):
                continue
            if source["content"]==fragment.get("content"):
                verified.append(source)
    return verified
