from datetime import datetime,timedelta
from app.core.security import SecurityContext
from app.db.database import fetch_one,fetch_all,execute,dumps,connect
from app.services.tasking import new_id

def get_customer(ctx: SecurityContext):
    row=fetch_one('SELECT * FROM customers WHERE id=? AND tenant_id=?',(ctx.user_id,ctx.tenant_id))
    if not row: raise PermissionError('CUSTOMER_NOT_FOUND')
    return row

def get_order(order_id, ctx: SecurityContext):
    row=fetch_one('SELECT * FROM orders WHERE id=? AND tenant_id=?',(order_id,ctx.tenant_id))
    if not row: raise ValueError('ORDER_NOT_FOUND')
    if row['user_id']!=ctx.user_id and ctx.role not in {'agent','admin'}: raise PermissionError('ORDER_ACCESS_DENIED')
    return row

def get_logistics(order_id, ctx):
    get_order(order_id,ctx); return fetch_one('SELECT * FROM logistics WHERE order_id=?',(order_id,))

def get_refunds(order_id,ctx):
    get_order(order_id,ctx); return fetch_all('SELECT * FROM refund_requests WHERE order_id=? ORDER BY created_at DESC',(order_id,))

def priority(category, vip_level, complaint=False, stale_hours=0):
    if complaint and vip_level=='vip': return 'P1'
    if category in {'refund_failed','payment_issue','logistics_abnormal'} or stale_hours>=24: return 'P2'
    return 'P3'

def sla_due(p):
    mins={'P0':15,'P1':30,'P2':120,'P3':480}[p]
    return (datetime.now()+timedelta(minutes=mins)).isoformat(timespec='seconds')

def assigned_group(category):
    return {'logistics_abnormal':'logistics_support','refund_review':'after_sales','complaint':'complaint_specialist','refund_duplicate':'after_sales'}.get(category,'customer_service')

def create_ticket(ctx, order_id, category, description, complaint=False, stale_hours=0, source='agent'):
    """Create or reuse an active ticket; keep the original dict return contract."""
    ticket, _ = create_ticket_with_result(
        ctx, order_id, category, description, complaint, stale_hours, source
    )
    return ticket


def create_ticket_with_result(ctx, order_id, category, description, complaint=False, stale_hours=0, source='agent'):
    """Return (ticket, created) so API callers can distinguish deduplication."""
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        existing = conn.execute(
            "SELECT * FROM tickets WHERE tenant_id=? AND user_id=? AND order_id IS ? AND category=? AND status IN ('open','in_progress') ORDER BY created_at DESC, id DESC LIMIT 1",
            (ctx.tenant_id, ctx.user_id, order_id, category),
        ).fetchone()
        if existing:
            return dict(existing), False

        customer = conn.execute(
            "SELECT * FROM customers WHERE id=? AND tenant_id=?",
            (ctx.user_id, ctx.tenant_id),
        ).fetchone()
        if customer is None:
            raise PermissionError("CUSTOMER_NOT_FOUND")
        ticket_priority = priority(category, customer['vip_level'], complaint, stale_hours)
        ticket_id = new_id('ticket')
        conn.execute(
            "INSERT INTO tickets(id,tenant_id,user_id,order_id,category,priority,status,description,assigned_group,sla_due_at,source) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (ticket_id, ctx.tenant_id, ctx.user_id, order_id, category, ticket_priority, 'open', description, assigned_group(category), sla_due(ticket_priority), source),
        )
        return dict(conn.execute('SELECT * FROM tickets WHERE id=?', (ticket_id,)).fetchone()), True


def submit_refund(ctx,order,reason):
    key=f"refund:{ctx.tenant_id}:{order['id']}"; old=fetch_one('SELECT * FROM refund_requests WHERE idempotency_key=?',(key,))
    if old: return {**old,'idempotent_reuse':True}
    rid=new_id('refund'); external='RF-'+rid[-8:].upper()
    execute('''INSERT INTO refund_requests(id,tenant_id,user_id,order_id,idempotency_key,amount,status,external_refund_id,reason) VALUES(?,?,?,?,?,?,?,?,?)''',(rid,ctx.tenant_id,ctx.user_id,order['id'],key,order['amount'],'accepted',external,reason))
    execute("UPDATE orders SET status='refund_processing' WHERE id=?",(order['id'],))
    return {**fetch_one('SELECT * FROM refund_requests WHERE id=?',(rid,)),'idempotent_reuse':False}
