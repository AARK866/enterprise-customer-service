from hashlib import sha256

from app.db.database import connect
from app.rag.chunking import sync_chunks
SCHEMA=r'''
CREATE TABLE IF NOT EXISTS customers(id TEXT PRIMARY KEY,tenant_id TEXT,user_name TEXT,vip_level TEXT,account_age_days INTEGER,recent_ticket_count INTEGER,recent_refund_count INTEGER,complaint_count_30d INTEGER);
CREATE TABLE IF NOT EXISTS orders(id TEXT PRIMARY KEY,tenant_id TEXT,user_id TEXT,amount REAL,status TEXT,payment_status TEXT,shipment_status TEXT,tracking_no TEXT,product_type TEXT,created_at TEXT,delivered_at TEXT);
CREATE TABLE IF NOT EXISTS logistics(order_id TEXT PRIMARY KEY,status TEXT,last_event TEXT,last_update_hours INTEGER,updated_at TEXT,FOREIGN KEY(order_id) REFERENCES orders(id));
CREATE TABLE IF NOT EXISTS knowledge(id TEXT PRIMARY KEY,category TEXT,product_type TEXT,title TEXT,version TEXT,status TEXT,effective_from TEXT,content TEXT,keywords_json TEXT,tenant_id TEXT NOT NULL DEFAULT 'TENANT-DEMO',document_key TEXT NOT NULL DEFAULT '',source_name TEXT,content_sha256 TEXT);
CREATE TABLE IF NOT EXISTS knowledge_chunks(
 id TEXT PRIMARY KEY,
 knowledge_id TEXT NOT NULL REFERENCES knowledge(id) ON DELETE CASCADE,
 chunk_index INTEGER NOT NULL CHECK(chunk_index>=0),
 start_offset INTEGER NOT NULL CHECK(start_offset>=0),
 end_offset INTEGER NOT NULL CHECK(end_offset>start_offset),
 content TEXT NOT NULL,
 content_sha256 TEXT NOT NULL,
 algorithm_version TEXT NOT NULL,
 UNIQUE(knowledge_id,chunk_index)
);
CREATE TABLE IF NOT EXISTS knowledge_embeddings(
 chunk_id TEXT NOT NULL REFERENCES knowledge_chunks(id) ON DELETE CASCADE,
 profile_key TEXT NOT NULL,
 chunk_sha256 TEXT NOT NULL,
 dimensions INTEGER NOT NULL CHECK(dimensions>0),
 vector_json TEXT NOT NULL,
 updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
 PRIMARY KEY(chunk_id,profile_key)
);
CREATE INDEX IF NOT EXISTS idx_knowledge_embeddings_profile_dimensions
 ON knowledge_embeddings(profile_key,dimensions,chunk_id);
CREATE TABLE IF NOT EXISTS refund_requests(id TEXT PRIMARY KEY,tenant_id TEXT,user_id TEXT,order_id TEXT,idempotency_key TEXT UNIQUE,amount REAL,status TEXT,external_refund_id TEXT,reason TEXT,created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS tickets(id TEXT PRIMARY KEY,tenant_id TEXT,user_id TEXT,order_id TEXT,category TEXT,priority TEXT,status TEXT,description TEXT,assigned_group TEXT,sla_due_at TEXT,source TEXT,created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS sla_alerts(
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 tenant_id TEXT NOT NULL,
 ticket_id TEXT NOT NULL,
 deadline_utc TEXT NOT NULL,
 alert_type TEXT NOT NULL CHECK(alert_type IN ('warning','overdue')),
 priority TEXT NOT NULL,
 remaining_seconds INTEGER NOT NULL,
 created_at TEXT NOT NULL,
 UNIQUE(tenant_id,ticket_id,deadline_utc,alert_type),
 FOREIGN KEY(ticket_id) REFERENCES tickets(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_sla_alerts_tenant_id ON sla_alerts(tenant_id,id DESC);
CREATE INDEX IF NOT EXISTS idx_tickets_sla_scan ON tickets(status,tenant_id);
CREATE TABLE IF NOT EXISTS tasks(id TEXT PRIMARY KEY,trace_id TEXT,tenant_id TEXT,user_id TEXT,intent TEXT,status TEXT,current_step TEXT,payload_json TEXT,result_json TEXT,error TEXT,created_at TEXT DEFAULT CURRENT_TIMESTAMP,updated_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE INDEX IF NOT EXISTS idx_tasks_trace_tenant ON tasks(trace_id,tenant_id);
CREATE TABLE IF NOT EXISTS refund_task_keys(
 tenant_id TEXT NOT NULL,
 user_id TEXT NOT NULL,
 idempotency_key TEXT NOT NULL,
 request_hash TEXT NOT NULL,
 task_id TEXT NOT NULL UNIQUE,
 created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
 PRIMARY KEY(tenant_id,user_id,idempotency_key),
 FOREIGN KEY(task_id) REFERENCES tasks(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS task_events(id INTEGER PRIMARY KEY AUTOINCREMENT,task_id TEXT,event_type TEXT,payload_json TEXT,created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS approval_records(id TEXT PRIMARY KEY,task_id TEXT,order_id TEXT,approver_role TEXT,sequence_no INTEGER,status TEXT,approver_user_id TEXT,comment TEXT,created_at TEXT DEFAULT CURRENT_TIMESTAMP,updated_at TEXT DEFAULT CURRENT_TIMESTAMP,decided_by_role TEXT);
CREATE INDEX IF NOT EXISTS idx_approval_task_sequence ON approval_records(task_id,sequence_no);
CREATE INDEX IF NOT EXISTS idx_task_event_cursor ON task_events(task_id,id);
CREATE TABLE IF NOT EXISTS trace_steps(id INTEGER PRIMARY KEY AUTOINCREMENT,trace_id TEXT,node TEXT,status TEXT,latency_ms INTEGER,input_json TEXT,output_json TEXT,error TEXT,created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS audit_logs(id INTEGER PRIMARY KEY AUTOINCREMENT,trace_id TEXT,actor_id TEXT,action TEXT,detail_json TEXT,created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS bad_cases(id INTEGER PRIMARY KEY AUTOINCREMENT,trace_id TEXT,query TEXT,error_type TEXT,root_cause TEXT,expected_result_json TEXT,fixed INTEGER DEFAULT 0,created_at TEXT DEFAULT CURRENT_TIMESTAMP);
'''
def legacy_document_key(row_id):
    # Only the known seed versions have an established shared identity.
    known = {
        "KB-REFUND-V2": "refund-electronics-policy",
        "KB-REFUND-V3": "refund-electronics-policy",
        "KB-LOGISTICS-V1": "logistics-abnormal-sop",
        "KB-INVOICE-V1": "electronic-invoice-guide",
    }
    return known.get(row_id, "legacy-" + sha256(row_id.encode()).hexdigest()[:24])


def init_schema():
    with connect() as c:
        c.executescript(SCHEMA)
        # Upgrade existing Day 09 databases without inventing legacy role evidence.
        c.execute("BEGIN IMMEDIATE")
        columns = {row["name"] for row in c.execute("PRAGMA table_info(approval_records)")}
        if "decided_by_role" not in columns:
            c.execute("ALTER TABLE approval_records ADD COLUMN decided_by_role TEXT")

        # Day 11 legacy documents originated in the single demo tenant.
        columns = {row["name"] for row in c.execute("PRAGMA table_info(knowledge)")}
        for name, declaration in [
            ("tenant_id", "TEXT NOT NULL DEFAULT 'TENANT-DEMO'"),
            ("document_key", "TEXT NOT NULL DEFAULT ''"),
            ("source_name", "TEXT"),
            ("content_sha256", "TEXT"),
        ]:
            if name not in columns:
                c.execute(f"ALTER TABLE knowledge ADD COLUMN {name} {declaration}")
        for row in c.execute(
            "SELECT id,content,document_key,content_sha256 FROM knowledge WHERE document_key='' OR content_sha256 IS NULL"
        ).fetchall():
            key = row["document_key"] or legacy_document_key(row["id"])
            digest = row["content_sha256"] or sha256((row["content"] or "").encode("utf-8")).hexdigest()
            c.execute("UPDATE knowledge SET document_key=?,content_sha256=? WHERE id=?", (key,digest,row["id"]))
        c.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_knowledge_version ON knowledge(tenant_id,document_key,version)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_knowledge_scope ON knowledge(tenant_id,status,category,product_type)")
        # Day 12: backfill existing documents without altering their immutable content.
        for row in c.execute("""SELECT k.id,k.content FROM knowledge k
            WHERE NOT EXISTS (SELECT 1 FROM knowledge_chunks ch WHERE ch.knowledge_id=k.id)""").fetchall():
            sync_chunks(c,row["id"],row["content"])
