"""Day 11: tenant-scoped immutable knowledge versions and publishing."""
from datetime import date, datetime, timezone
from hashlib import sha256

from app.core.security import SecurityContext
from app.db.database import connect, dumps, loads
from app.services.tasking import new_id
from app.rag.chunking import make_chunks, read_chunks, sync_chunks

READ_ALL_ROLES = {"agent", "admin"}
READ_ROLES = READ_ALL_ROLES | {"customer", "refund_specialist", "service_manager"}


class KnowledgeConflict(Exception):
    """Version or lifecycle conflict."""


def today_utc():
    return datetime.now(timezone.utc).date()


def is_effective(row, day=None):
    try:
        value = row["effective_from"]
        parsed = date.fromisoformat(value)
        return parsed.isoformat() == value and parsed <= (day or today_utc())
    except (ValueError, TypeError):
        return False


def require_read(ctx: SecurityContext):
    if ctx.role not in READ_ROLES:
        raise PermissionError("KNOWLEDGE_READ_ROLE_REQUIRED")


def require_admin(ctx: SecurityContext):
    if ctx.role != "admin" or not ctx.user_id.strip():
        raise PermissionError("KNOWLEDGE_ADMIN_REQUIRED")


def decode_row(row):
    result = dict(row)
    values = loads(result.pop("keywords_json", "[]"), [])
    result["keywords"] = [x for x in values if isinstance(x,str)] if isinstance(values,list) else []
    return result


DOCUMENT_SELECT = """SELECT knowledge.*, (SELECT COUNT(*) FROM knowledge_chunks ch
    WHERE ch.knowledge_id=knowledge.id) AS chunk_count FROM knowledge"""


def visible_active_documents(tenant_id, category=None, product_type=None):
    """Published document listing with effective-date and tenant filtering."""
    with connect() as conn:
        sql = DOCUMENT_SELECT + " WHERE tenant_id=? AND status='active'"
        args = [tenant_id]
        if category:
            sql += " AND category=?"
            args.append(category)
        if product_type:
            sql += " AND product_type IN (?, 'all')"
            args.append(product_type)
        rows = conn.execute(sql + " ORDER BY effective_from DESC,id", args).fetchall()
    day = today_utc()
    return [decode_row(row) for row in rows if is_effective(row, day)]


def visible_active_chunks(tenant_id, category=None, product_type=None, *, conn=None):
    """Join through the owning document, never trust a chunk's own visibility."""
    sql = """SELECT k.id,k.tenant_id,k.document_key,k.category,k.product_type,k.title,
        k.version,k.status,k.effective_from,k.keywords_json,k.source_name,k.content_sha256,
        ch.id AS chunk_id,ch.chunk_index,ch.start_offset,ch.end_offset,ch.content,
        ch.content_sha256 AS chunk_sha256,ch.algorithm_version
        FROM knowledge_chunks ch JOIN knowledge k ON k.id=ch.knowledge_id
        WHERE k.tenant_id=? AND k.status='active'
        AND ch.end_offset<=length(k.content)
        AND ch.content=substr(k.content,ch.start_offset+1,ch.end_offset-ch.start_offset)"""
    args = [tenant_id]
    if category:
        sql += " AND k.category=?"
        args.append(category)
    if product_type:
        sql += " AND k.product_type IN (?, 'all')"
        args.append(product_type)
    if conn is None:
        with connect() as db:
            return visible_active_chunks(tenant_id,category,product_type,conn=db)
    rows = conn.execute(sql + " ORDER BY k.effective_from DESC,k.id,ch.chunk_index",args).fetchall()
    day = today_utc()
    return [decode_row(row) for row in rows if is_effective(row,day)]


def list_chunks(ctx, row_id):
    require_read(ctx)
    with connect() as conn:
        # A consistent snapshot for visibility and the associated chunk rows.
        conn.execute("BEGIN")
        row = conn.execute(DOCUMENT_SELECT + " WHERE id=? AND tenant_id=?", (row_id,ctx.tenant_id)).fetchone()
        if row is None or (ctx.role not in READ_ALL_ROLES and
                           (row["status"] != "active" or not is_effective(row))):
            raise LookupError("KNOWLEDGE_NOT_FOUND")
        items = read_chunks(conn,row_id)
        return {"knowledge_id":row_id,"version":row["version"],"chunk_count":len(items),"items":items}


def reindex_document(ctx, row_id, reason):
    require_admin(ctx)
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM knowledge WHERE id=? AND tenant_id=?",(row_id,ctx.tenant_id)).fetchone()
        if row is None:
            raise LookupError("KNOWLEDGE_NOT_FOUND")
        result = sync_chunks(conn,row_id,row["content"])
        if result["changed"]:
            _audit(conn,ctx,"knowledge_chunks_reindexed",{
                "knowledge_id":row_id,"document_key":row["document_key"],"version":row["version"],
                "reason":reason,"chunk_count":result["chunk_count"],
            })
        return {"knowledge_id":row_id,**result}


def list_documents(ctx, status=None, category=None, document_key=None, limit=100, offset=0):
    require_read(ctx)
    if ctx.role not in READ_ALL_ROLES:
        if status and status != "active":
            raise PermissionError("KNOWLEDGE_HISTORY_FORBIDDEN")
        rows = visible_active_documents(ctx.tenant_id, category=category)
        if document_key:
            rows = [row for row in rows if row["document_key"] == document_key]
        return rows[offset:offset + limit]
    sql = DOCUMENT_SELECT + " WHERE tenant_id=?"
    args = [ctx.tenant_id]
    for column,value in (("status", status), ("category", category), ("document_key", document_key)):
        if value is not None:
            sql += f" AND {column}=?"
            args.append(value)
    with connect() as conn:
        rows = conn.execute(sql + " ORDER BY document_key,effective_from DESC,id LIMIT ? OFFSET ?",
                            [*args,limit,offset]).fetchall()
    return [decode_row(row) for row in rows]


def _audit(conn, ctx, action, detail):
    conn.execute("INSERT INTO audit_logs(trace_id,actor_id,action,detail_json) VALUES(?,?,?,?)",
                 (new_id("trace"),ctx.user_id,action,dumps({"tenant_id":ctx.tenant_id,**detail})))


def create_draft(ctx, data):
    require_admin(ctx)
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        existing = conn.execute(
            "SELECT category,product_type,version FROM knowledge WHERE tenant_id=? AND document_key=?",
            (ctx.tenant_id,data.document_key),
        ).fetchall()
        if any(row["version"] == data.version for row in existing):
            raise KnowledgeConflict("KNOWLEDGE_VERSION_EXISTS")
        if any(row["category"] != data.category or row["product_type"] != data.product_type for row in existing):
            raise KnowledgeConflict("KNOWLEDGE_DOCUMENT_SCOPE_IMMUTABLE")
        row_id = new_id("kb")
        digest = sha256(data.content.encode("utf-8")).hexdigest()
        conn.execute(
            """INSERT INTO knowledge(id,tenant_id,document_key,category,product_type,title,version,status,
               effective_from,content,keywords_json,source_name,content_sha256)
               VALUES(?,?,?,?,?,?,?,'draft',?,?,?,?,?)""",
            (row_id,ctx.tenant_id,data.document_key,data.category,data.product_type,data.title,data.version,
             data.effective_from.isoformat(),data.content,dumps(data.keywords),data.source_name,digest),
        )
        index_result = sync_chunks(conn,row_id,data.content)
        _audit(conn,ctx,"knowledge_draft_created",{
            "knowledge_id":row_id,"document_key":data.document_key,"version":data.version,"content_sha256":digest,
            "source_name":data.source_name,"chunk_count":index_result["chunk_count"],
        })
        return decode_row(conn.execute(DOCUMENT_SELECT + " WHERE id=?", (row_id,)).fetchone())


def change_status(ctx, row_id, expected_status, target, reason):
    require_admin(ctx)
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM knowledge WHERE id=? AND tenant_id=?", (row_id,ctx.tenant_id)).fetchone()
        if row is None:
            raise LookupError("KNOWLEDGE_NOT_FOUND")
        if row["status"] != expected_status:
            raise KnowledgeConflict("KNOWLEDGE_STATUS_CONFLICT")
        if (expected_status,target) not in {("draft","active"),("draft","inactive"),("active","inactive")}:
            raise KnowledgeConflict("KNOWLEDGE_INVALID_TRANSITION")
        retired = []
        if target == "active":
            if not is_effective(row):
                raise KnowledgeConflict("KNOWLEDGE_NOT_EFFECTIVE_YET")
            expected = make_chunks(row_id,row["content"])
            if not expected or read_chunks(conn,row_id) != expected:
                raise KnowledgeConflict("KNOWLEDGE_CHUNKS_NOT_READY")
            previous = conn.execute(
                """SELECT id,effective_from FROM knowledge WHERE tenant_id=? AND document_key=? AND status='active' AND id<>?""",
                 (ctx.tenant_id,row["document_key"],row_id),
            ).fetchall()
            if any(is_effective(old) and old["effective_from"] > row["effective_from"] for old in previous):
                raise KnowledgeConflict("KNOWLEDGE_OLDER_EFFECTIVE_DATE")
            retired = [old["id"] for old in previous]
            conn.execute(
                """UPDATE knowledge SET status='inactive' WHERE tenant_id=? AND document_key=? AND status='active' AND id<>?""",
                (ctx.tenant_id,row["document_key"],row_id),
            )
        conn.execute("UPDATE knowledge SET status=? WHERE id=? AND tenant_id=?", (target,row_id,ctx.tenant_id))
        _audit(conn,ctx,"knowledge_status_changed",{
            "knowledge_id":row_id,"document_key":row["document_key"],"version":row["version"],
            "from_status":expected_status,"to_status":target,"reason":reason,"retired_ids":retired,
            "content_sha256":row["content_sha256"],
        })
        return {"document":decode_row(conn.execute(DOCUMENT_SELECT + " WHERE id=?",(row_id,)).fetchone()),
                "retired_ids":retired}
