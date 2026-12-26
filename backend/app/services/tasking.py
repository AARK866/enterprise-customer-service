import time
import hashlib
import json
from uuid import uuid4
from app.db.database import execute,fetch_one,fetch_all,dumps,loads,connect

def new_id(prefix): return f'{prefix}_{uuid4().hex[:16]}'
class IdempotencyConflict(Exception):
    """The same request key was used for a different request."""


def create_task(ctx,intent,payload,idempotency_key=None):
    # The request key identifies a logical refund submission, not an order.
    # The refund table independently prevents a second monetary operation.
    key = idempotency_key if intent == 'refund' else None
    fingerprint = hashlib.sha256(json.dumps(
        {'intent': intent, 'payload': payload}, ensure_ascii=False,
        sort_keys=True, separators=(',', ':'),
    ).encode('utf-8')).hexdigest() if key else None
    tid, trace = new_id('task'), new_id('trace')
    with connect() as conn:
        conn.execute('BEGIN IMMEDIATE')
        if key:
            existing = conn.execute(
                """SELECT k.request_hash,t.id,t.trace_id,t.status
                   FROM refund_task_keys k JOIN tasks t ON t.id=k.task_id
                   WHERE k.tenant_id=? AND k.user_id=? AND k.idempotency_key=?""",
                (ctx.tenant_id,ctx.user_id,key),
            ).fetchone()
            if existing:
                if existing['request_hash'] != fingerprint:
                    raise IdempotencyConflict('IDEMPOTENCY_KEY_CONFLICT')
                return {'task_id':existing['id'],'trace_id':existing['trace_id'],
                        'status':existing['status'],'idempotent_reuse':True}
        conn.execute('INSERT INTO tasks(id,trace_id,tenant_id,user_id,intent,status,current_step,payload_json,result_json) VALUES(?,?,?,?,?,?,?,?,?)',
                     (tid,trace,ctx.tenant_id,ctx.user_id,intent,'pending','queued',dumps(payload),'{}'))
        conn.execute('INSERT INTO task_events(task_id,event_type,payload_json) VALUES(?,?,?)',
                     (tid,'task_created',dumps({'trace_id':trace,'intent':intent})))
        if key:
            conn.execute('INSERT INTO refund_task_keys(tenant_id,user_id,idempotency_key,request_hash,task_id) VALUES(?,?,?,?,?)',
                         (ctx.tenant_id,ctx.user_id,key,fingerprint,tid))
    result={'task_id':tid,'trace_id':trace,'status':'pending'}
    if key:
        result['idempotent_reuse']=False
    return result
def get_task(tid):
    r=fetch_one('SELECT * FROM tasks WHERE id=?',(tid,));
    if not r:return None
    r['payload']=loads(r.pop('payload_json','{}'),{}); r['result']=loads(r.pop('result_json','{}'),{}); return r
def get_visible_task(tid, ctx):
    if ctx.role not in {"customer", "agent", "admin", "refund_specialist", "service_manager"}:
        raise PermissionError("TASK_ROLE_NOT_ALLOWED")
    task = get_task(tid)
    if task is None or task["tenant_id"] != ctx.tenant_id:
        raise LookupError("TASK_NOT_FOUND")
    if ctx.role == "customer" and task["user_id"] != ctx.user_id:
        raise PermissionError("TASK_ACCESS_DENIED")
    if ctx.role in {"refund_specialist", "service_manager"} and task["intent"] != "refund":
        raise PermissionError("TASK_ACCESS_DENIED")
    return task


def update_task(tid,status=None,current_step=None,result=None,error=None):
    r=fetch_one('SELECT * FROM tasks WHERE id=?',(tid,));
    if not r:return
    execute('UPDATE tasks SET status=?,current_step=?,result_json=?,error=?,updated_at=CURRENT_TIMESTAMP WHERE id=?',(status or r['status'],current_step or r['current_step'],dumps(result) if result is not None else r['result_json'],error,tid))
def claim_next_task():
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        r=conn.execute("SELECT id FROM tasks WHERE status IN ('pending','resume_pending') ORDER BY created_at,id LIMIT 1").fetchone()
        if not r:return None
        conn.execute("UPDATE tasks SET status='running',updated_at=CURRENT_TIMESTAMP WHERE id=?",(r['id'],))
        task_id=r['id']
    return get_task(task_id)
def emit_event(tid,event_type,payload): execute('INSERT INTO task_events(task_id,event_type,payload_json) VALUES(?,?,?)',(tid,event_type,dumps(payload)))
def list_events(tid,after=0,limit=None):
    sql = 'SELECT * FROM task_events WHERE task_id=? AND id>? ORDER BY id'
    args = (tid,after)
    if limit is not None:
        sql += ' LIMIT ?'
        args += (limit,)
    rows=fetch_all(sql,args)
    for r in rows:r['payload']=loads(r.pop('payload_json','{}'),{})
    return rows
def mark_task_failed(tid, error):
    with connect() as conn:
        conn.execute("UPDATE tasks SET status='failed',current_step='failed',error=?,updated_at=CURRENT_TIMESTAMP WHERE id=?",
                     (str(error),tid))
        conn.execute("INSERT INTO task_events(task_id,event_type,payload_json) VALUES(?,?,?)",
                     (tid,"task_failed",dumps({"status":"failed"})))


def trace_step(trace,node,input_data,fn):
    st=time.perf_counter()
    try:
        out=fn(); ms=int((time.perf_counter()-st)*1000); execute('INSERT INTO trace_steps(trace_id,node,status,latency_ms,input_json,output_json) VALUES(?,?,?,?,?,?)',(trace,node,'success',ms,dumps(input_data),dumps(out))); return out
    except Exception as e:
        ms=int((time.perf_counter()-st)*1000); execute('INSERT INTO trace_steps(trace_id,node,status,latency_ms,input_json,output_json,error) VALUES(?,?,?,?,?,?,?)',(trace,node,'failed',ms,dumps(input_data),'{}',str(e))); raise
