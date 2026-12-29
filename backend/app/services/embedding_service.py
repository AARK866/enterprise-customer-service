"""Tenant-scoped embedding cache; model calls never hold SQLite write locks."""
from hashlib import sha256
import json

from app.db.database import connect, dumps
from app.rag.chunking import make_chunks, read_chunks
from app.rag.embeddings import EmbeddingError, current_profile, embed_texts, normalized_vector
from app.services.knowledge_service import (
    KnowledgeConflict, READ_ALL_ROLES, _audit, is_effective, require_admin, require_read,
)


def _chunk_id(row):
    return row.get("chunk_id",row["id"])


def _chunk_sha(row):
    return row.get("chunk_sha256",row["content_sha256"])


def cached_vectors(conn,tenant_id,rows,profile):
    """Validate and return only current-profile vectors of the authorized rows."""
    wanted = {_chunk_id(row):row for row in rows}
    found = {}
    ids = list(wanted)
    profile_key=profile.key
    for i in range(0,len(ids),200):
        batch=ids[i:i+200]
        marks=",".join("?" for _ in batch)
        records=conn.execute(f"""SELECT e.chunk_id,e.chunk_sha256,e.dimensions,e.vector_json FROM knowledge_embeddings e
            JOIN knowledge_chunks c ON c.id=e.chunk_id
            JOIN knowledge k ON k.id=c.knowledge_id
            WHERE k.tenant_id=? AND e.profile_key=? AND e.dimensions=?
              AND e.chunk_sha256=c.content_sha256 AND e.chunk_id IN ({marks})""",
            (tenant_id,profile_key,profile.dimensions,*batch))
        for record in records:
            chunk=wanted[record["chunk_id"]]
            digest=_chunk_sha(chunk)
            if (record["chunk_sha256"]!=digest or record["dimensions"]!=profile.dimensions
                    or sha256(chunk["content"].encode("utf-8")).hexdigest()!=digest):
                continue
            try:
                found[record["chunk_id"]]=normalized_vector(json.loads(record["vector_json"]),
                    profile.dimensions,allow_zero=profile.provider=="mock")
            except (EmbeddingError,ValueError,TypeError):
                # Treat corrupted cache like missing data, never rank it.
                continue
    return found


def _load_document(conn,ctx,knowledge_id):
    row=conn.execute("SELECT * FROM knowledge WHERE id=? AND tenant_id=?",
                     (knowledge_id,ctx.tenant_id)).fetchone()
    if row is None or (ctx.role not in READ_ALL_ROLES and
                      (row["status"]!="active" or not is_effective(row))):
        raise LookupError("KNOWLEDGE_NOT_FOUND")
    return dict(row),read_chunks(conn,knowledge_id)


def _status(knowledge_id,profile,chunks,vectors):
    count=len(vectors)
    return {"knowledge_id":knowledge_id,"provider":profile.provider,"model":profile.model,
            "dimensions":profile.dimensions,"chunk_count":len(chunks),"indexed_chunks":count,
            "searchable_chunks":sum(any(v) for v in vectors.values()),
            "status":("disabled" if profile.provider=="disabled" else
                      "ready" if count and count==len(chunks) else "partial" if count else "missing")}


def index_status(ctx,knowledge_id):
    require_read(ctx)
    with connect() as conn:
        conn.execute("BEGIN")
        _,chunks=_load_document(conn,ctx,knowledge_id)
        profile=current_profile()
        vectors=cached_vectors(conn,ctx.tenant_id,chunks,profile) if profile.provider!="disabled" else {}
        return _status(knowledge_id,profile,chunks,vectors)


def build_index(ctx,knowledge_id,reason,*,force=False,confirm_external=False):
    require_admin(ctx)
    with connect() as conn:
        conn.execute("BEGIN")
        document,chunks=_load_document(conn,ctx,knowledge_id)
        if not chunks or chunks!=make_chunks(knowledge_id,document["content"]):
            raise KnowledgeConflict("KNOWLEDGE_CHUNKS_NOT_READY")
        profile=current_profile()
        if profile.provider=="disabled":
            raise EmbeddingError("EMBEDDING_DISABLED")
        existing=cached_vectors(conn,ctx.tenant_id,chunks,profile)
    pending=[c for c in chunks if force or c["id"] not in existing]
    if not pending:
        return {**_status(knowledge_id,profile,chunks,existing),"built_chunks":0}
    if profile.provider=="openai_compatible" and not confirm_external:
        raise KnowledgeConflict("EMBEDDING_EXTERNAL_CONFIRMATION_REQUIRED")

    # Do not hold a database transaction across provider calls.
    vectors=embed_texts(profile,[c["content"] for c in pending])
    if len(vectors)!=len(pending):
        raise EmbeddingError("EMBEDDING_INVALID_RESPONSE")
    vectors=[normalized_vector(v,profile.dimensions,allow_zero=profile.provider=="mock") for v in vectors]

    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        current_doc,current_chunks=_load_document(conn,ctx,knowledge_id)
        if current_chunks!=chunks or current_doc["content_sha256"]!=document["content_sha256"]:
            raise KnowledgeConflict("EMBEDDING_SOURCE_CHANGED")
        existing=cached_vectors(conn,ctx.tenant_id,current_chunks,profile)
        built=0
        for chunk,vector in zip(pending,vectors):
            if not force and chunk["id"] in existing:
                continue
            conn.execute("""INSERT INTO knowledge_embeddings(chunk_id,profile_key,chunk_sha256,dimensions,vector_json)
                VALUES(?,?,?,?,?) ON CONFLICT(chunk_id,profile_key) DO UPDATE SET
                chunk_sha256=excluded.chunk_sha256,dimensions=excluded.dimensions,
                vector_json=excluded.vector_json,updated_at=CURRENT_TIMESTAMP""",
                (chunk["id"],profile.key,chunk["content_sha256"],profile.dimensions,dumps(vector)))
            existing[chunk["id"]]=vector
            built+=1
        if built:
            _audit(conn,ctx,"knowledge_embeddings_built",{
                "knowledge_id":knowledge_id,"document_key":document["document_key"],
                "version":document["version"],"provider":profile.provider,"model":profile.model,
                "dimensions":profile.dimensions,"built_chunks":built,"force":force,"reason":reason,
            })
        return {**_status(knowledge_id,profile,current_chunks,existing),"built_chunks":built}
