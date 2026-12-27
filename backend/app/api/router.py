import asyncio,json
from fastapi import APIRouter,Depends,HTTPException,Path,Query,Response,Header
from fastapi.responses import StreamingResponse
from app.api.schemas import ChatRequest,OrderQueryResponse,MockCaseRequest,ApprovalDecision,BadCaseCreate,TicketCreateRequest,TicketCreateResponse,TicketItem,TicketStatusRequest,TicketStatusResponse,LogisticsQueryResponse,RefundAssessment,RefundItem,RefundStatusRequest,RefundStatusResponse,ComplaintAssessment,ComplaintEscalationRequest,ComplaintEscalationResponse
from app.core.config import settings
from app.core.security import SecurityContext,get_security_context
from app.db.database import fetch_all,fetch_one,execute,loads,dumps,connect
from app.fixtures.mock_data import MOCK_CASES
from app.rag.hybrid import retrieve
from app.services.router import route_intent
from app.services.logistics_service import lookup_logistics, handle_logistics_query
from app.services.order_query import query_order
from app.services.refund_service import assess_refund
from app.services.complaint_service import assess_complaint, escalate_complaint, ComplaintConflict
from app.services.refund_lifecycle import get_refund, change_refund_status, RefundStatusConflict
from app.services.ticket_service import create_customer_ticket
from app.services.ticket_query import get_ticket, list_tickets
from app.services.ticket_status import change_ticket_status, TicketStatusConflict
from app.services.tasking import create_task,get_task,list_events,IdempotencyConflict
from app.api.sla import router as sla_router

router=APIRouter(prefix='/api/v1')
router.include_router(sla_router)

@router.get('/runtime')
def runtime():
    try: import langgraph; lg=True
    except Exception: lg=False
    return {'mock_mode':settings.mock_mode,'deepseek_model':settings.deepseek_model,'langgraph_available':lg,'database':settings.database_path}
@router.get('/mock-cases')
def mock_cases(): return MOCK_CASES
@router.post('/mock-cases/run')
def run_mock(body:MockCaseRequest):
    c=next((x for x in MOCK_CASES if x['case_key']==body.case_key),None)
    if not c: raise HTTPException(404,'mock case not found')
    ctx=SecurityContext(c['user_id'],'TENANT-DEMO','customer'); return _chat(ChatRequest(message=c['message']),ctx)
@router.get('/orders/{order_id}', response_model=OrderQueryResponse)
def order_detail(
    order_id: str = Path(pattern=r"^O\d{5}$", description="订单编号，例如 O10001"),
    ctx: SecurityContext = Depends(get_security_context),
):
    """查询当前用户有权访问的订单。"""
    try:
        return query_order(order_id, ctx)
    except PermissionError as e:
        raise HTTPException(403, str(e))
    except ValueError as e:
        raise HTTPException(404, str(e))


@router.get('/orders/{order_id}/logistics', response_model=LogisticsQueryResponse)
def order_logistics(
    order_id: str = Path(pattern=r"^O\d{5}$", description="订单编号，例如 O10001"),
    ctx: SecurityContext = Depends(get_security_context),
):
    """查询物流快照和异常判断，不自动建单。"""
    try:
        return lookup_logistics(order_id, ctx)
    except PermissionError as e:
        raise HTTPException(403, str(e))
    except ValueError as e:
        raise HTTPException(404, str(e))


@router.get('/orders/{order_id}/refund-assessment', response_model=RefundAssessment)
def refund_assessment(
    order_id: str = Path(pattern=r"^O\d{5}$", description="订单编号，例如 O10002"),
    ctx: SecurityContext = Depends(get_security_context),
):
    """Read-only: evaluate eligibility and risk without creating a task or refund."""
    try:
        return assess_refund(order_id, ctx)
    except PermissionError as e:
        raise HTTPException(403, str(e))
    except ValueError as e:
        raise HTTPException(404, str(e))


@router.post('/orders/{order_id}/complaint-assessment', response_model=ComplaintAssessment)
def complaint_assessment(
    body: ChatRequest,
    order_id: str = Path(pattern=r"^O\d{5}$", description="订单编号，例如 O10005"),
    ctx: SecurityContext = Depends(get_security_context),
):
    """Read-only complaint triage; does not create or change tickets."""
    try:
        return assess_complaint(ctx, order_id, body.message)
    except PermissionError as e: raise HTTPException(403,str(e))
    except ValueError as e: raise HTTPException(404,str(e))


@router.post('/chat')
def chat(
    body:ChatRequest,
    ctx:SecurityContext=Depends(get_security_context),
    idempotency_key: str | None = Header(default=None, alias='Idempotency-Key', pattern=r'^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$'),
):
    return _chat(body,ctx,idempotency_key)
def _chat(body,ctx,idempotency_key=None):
    r=route_intent(body.message); intent=r['intent']; oid=r.get('order_id')
    if intent=='faq':
        docs=retrieve(body.message,top_n=3); answer=docs[0]['content'] if docs else '当前知识库没有足够依据。'; return {'mode':'direct_rag','intent':intent,'answer':answer,'citations':[{'title':x['title'],'version':x['version']} for x in docs]}
    if intent=='chat': return {'mode':'chat','intent':intent,'answer':'你好，我可以帮你查询订单、物流、退款政策或创建售后工单。'}
    if not oid: raise HTTPException(400,'请提供订单号，例如 O10001')
    try:
        if intent=='order_query':
            order = query_order(oid, ctx)
            return {'mode':'direct_tool','intent':intent,'order':order,'answer':f"订单 {order['id']} 当前状态为 {order['status']}，订单金额为 {order['amount']:.2f} 元。"}
        if intent=='logistics_query':
            return handle_logistics_query(oid, ctx)
        if intent=='refund':
            if ctx.role!='customer': raise PermissionError('CUSTOMER_ROLE_REQUIRED')
            assess_refund(oid, ctx)  # Reject unauthorized requests before creating tasks.
        if intent=='complaint':
            if ctx.role!='customer': raise PermissionError('CUSTOMER_ROLE_REQUIRED')
            assess_complaint(ctx, oid, body.message)
    except PermissionError as e: raise HTTPException(403,str(e))
    except ValueError as e: raise HTTPException(404,str(e))
    try:
        return {'mode':'workflow','intent':intent,**create_task(
            ctx,intent,{'message':body.message,'order_id':oid,'role':ctx.role},idempotency_key)}
    except IdempotencyConflict as e:
        raise HTTPException(409,str(e))

@router.get('/tasks/{task_id}')
def task(task_id):
    x=get_task(task_id)
    if not x: raise HTTPException(404,'task not found')
    return x
@router.get('/tasks/{task_id}/events')
async def events(task_id):
    async def stream():
        last=0; idle=0
        while True:
            es=list_events(task_id,last)
            for e in es:
                last=e['id']; yield f"data: {json.dumps({'id':e['id'],'event_type':e['event_type'],'created_at':e['created_at'],**e['payload']},ensure_ascii=False)}\n\n"
            t=get_task(task_id)
            if t and t['status'] in {'completed','failed'} and not es: break
            idle+=1
            if idle>240: break
            await asyncio.sleep(.5)
    return StreamingResponse(stream(),media_type='text/event-stream')
@router.get('/tickets', response_model=list[TicketItem])
def tickets(
    status: str | None = Query(default=None, min_length=1, max_length=30),
    priority: str | None = Query(default=None, pattern=r"^P[0-3]$"),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    ctx: SecurityContext = Depends(get_security_context),
):
    """List tickets visible to the current customer or support agent."""
    try:
        return list_tickets(
            ctx, status=status, priority=priority, limit=limit, offset=offset
        )
    except PermissionError as e:
        raise HTTPException(403, str(e))


@router.get('/tickets/{ticket_id}', response_model=TicketItem)
def ticket_detail(
    ticket_id: str,
    ctx: SecurityContext = Depends(get_security_context),
):
    """Return a ticket detail after tenant and ownership checks."""
    try:
        ticket = get_ticket(ctx, ticket_id)
    except PermissionError as e:
        raise HTTPException(403, str(e))
    if ticket is None:
        raise HTTPException(404, "TICKET_NOT_FOUND")
    return ticket


@router.patch('/tickets/{ticket_id}/status', response_model=TicketStatusResponse)
def update_ticket_status(
    ticket_id: str,
    body: TicketStatusRequest,
    ctx: SecurityContext = Depends(get_security_context),
):
    """Advance one step in the ticket lifecycle (support staff only)."""
    try:
        ticket, changed = change_ticket_status(
            ctx, ticket_id, body.expected_status, body.status
        )
    except PermissionError as e:
        raise HTTPException(403, str(e))
    except LookupError as e:
        raise HTTPException(404, str(e))
    except TicketStatusConflict as e:
        raise HTTPException(409, str(e))
    return {"changed": changed, "ticket": ticket}


@router.patch('/tickets/{ticket_id}/priority', response_model=ComplaintEscalationResponse)
def complaint_escalation(ticket_id: str, body: ComplaintEscalationRequest,
                         ctx: SecurityContext = Depends(get_security_context)):
    """Staff-only escalation of an active complaint ticket."""
    try:
        return escalate_complaint(ctx, ticket_id, body.expected_priority, body.priority, body.reason)
    except PermissionError as e: raise HTTPException(403,str(e))
    except LookupError as e: raise HTTPException(404,str(e))
    except ComplaintConflict as e: raise HTTPException(409,str(e))


@router.post('/tickets', response_model=TicketCreateResponse)
def create_ticket_endpoint(
    body: TicketCreateRequest,
    response: Response,
    ctx: SecurityContext = Depends(get_security_context),
):
    """Create a customer ticket after checking customer and order ownership."""
    try:
        ticket, created = create_customer_ticket(
            ctx, body.order_id, body.category, body.description
        )
    except PermissionError as e:
        raise HTTPException(403, str(e))
    except ValueError as e:
        raise HTTPException(404, str(e))
    except ComplaintConflict as e:
        raise HTTPException(409,str(e))

    response.status_code = 201 if created else 200
    return {"created": created, "ticket": ticket}
@router.get('/refunds')
def refunds(
    ctx: SecurityContext=Depends(get_security_context),
    status: str | None = Query(default=None, pattern=r'^(accepted|processing|succeeded|failed)$'),
):
    if ctx.role not in {'customer','agent','admin'}: raise HTTPException(403,'REFUND_ROLE_NOT_ALLOWED')
    sql='SELECT * FROM refund_requests WHERE tenant_id=?'
    params=[ctx.tenant_id]
    if ctx.role == 'customer':
        sql+=' AND user_id=?'
        params.append(ctx.user_id)
    if status:
        sql+=' AND status=?'
        params.append(status)
    return fetch_all(sql+' ORDER BY created_at DESC,id DESC',tuple(params))


@router.get('/refunds/{refund_id}',response_model=RefundItem)
def refund_detail(refund_id:str,ctx:SecurityContext=Depends(get_security_context)):
    try:
        return get_refund(ctx,refund_id)
    except LookupError as e: raise HTTPException(404,str(e))
    except PermissionError as e: raise HTTPException(403,str(e))


@router.patch('/refunds/{refund_id}/status',response_model=RefundStatusResponse)
def refund_status(refund_id:str,body:RefundStatusRequest,ctx:SecurityContext=Depends(get_security_context)):
    try:
        refund,changed=change_refund_status(ctx,refund_id,body.expected_status,body.status,body.comment)
        return {'refund':refund,'changed':changed}
    except LookupError as e: raise HTTPException(404,str(e))
    except PermissionError as e: raise HTTPException(403,str(e))
    except RefundStatusConflict as e: raise HTTPException(409,str(e))


@router.get('/approvals')
def approvals(ctx: SecurityContext=Depends(get_security_context)):
    if ctx.role not in {'agent','admin'}: raise HTTPException(403,'STAFF_ROLE_REQUIRED')
    return fetch_all("""SELECT a.* FROM approval_records a JOIN tasks t ON t.id=a.task_id
                        WHERE t.tenant_id=? ORDER BY a.created_at DESC,a.sequence_no""",(ctx.tenant_id,))


@router.post('/approvals/{approval_id}/decision')
def approve(approval_id,body:ApprovalDecision,ctx: SecurityContext=Depends(get_security_context)):
    if ctx.role not in {'agent','admin'}: raise HTTPException(403,'STAFF_ROLE_REQUIRED')
    if body.status not in {'approved','rejected'}: raise HTTPException(400,'status must approved/rejected')
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        a=conn.execute("""SELECT a.*,t.status AS task_status FROM approval_records a
                          JOIN tasks t ON t.id=a.task_id WHERE a.id=? AND t.tenant_id=?""",
                       (approval_id,ctx.tenant_id)).fetchone()
        if not a: raise HTTPException(404,'approval not found')
        if a['status']!='pending' or a['task_status']!='waiting_approval':
            raise HTTPException(409,'APPROVAL_NOT_PENDING')
        prior=conn.execute("SELECT * FROM approval_records WHERE task_id=? AND sequence_no<? AND status!='approved' ORDER BY sequence_no LIMIT 1",
                           (a['task_id'],a['sequence_no'])).fetchone()
        if prior: raise HTTPException(409,f"请先完成前置审批：{prior['approver_role']}")
        conn.execute('UPDATE approval_records SET status=?,approver_user_id=?,comment=?,updated_at=CURRENT_TIMESTAMP WHERE id=?',
                     (body.status,ctx.user_id,body.comment,approval_id))
        if body.status=='rejected':
            conn.execute("UPDATE approval_records SET status='cancelled' WHERE task_id=? AND status='pending'",(a['task_id'],))
        allrows=[dict(r) for r in conn.execute('SELECT * FROM approval_records WHERE task_id=? ORDER BY sequence_no',(a['task_id'],))]
        if any(r['status']=='rejected' for r in allrows) or all(r['status']=='approved' for r in allrows):
            conn.execute("UPDATE tasks SET status='resume_pending',current_step='approval_resume',updated_at=CURRENT_TIMESTAMP WHERE id=?",(a['task_id'],))
        return {'approval':next(r for r in allrows if r['id']==approval_id),'all':allrows}


@router.get('/knowledge')
def knowledge():
    rows=fetch_all('SELECT * FROM knowledge ORDER BY category,effective_from DESC')
    for r in rows:r['keywords']=loads(r.pop('keywords_json','[]'),[])
    return rows
@router.get('/traces')
def traces(limit:int=300):
    rows=fetch_all('SELECT * FROM trace_steps ORDER BY id DESC LIMIT ?',(min(limit,1000),))
    for r in rows:r['input']=loads(r.pop('input_json','{}'),{});r['output']=loads(r.pop('output_json','{}'),{})
    return rows
@router.get('/dashboard')
def dashboard():
    return {'tickets_total':fetch_one('SELECT COUNT(*) c FROM tickets')['c'],'open_tickets':fetch_one("SELECT COUNT(*) c FROM tickets WHERE status IN ('open','in_progress')")['c'],'refund_total':float(fetch_one("SELECT COALESCE(SUM(amount),0) v FROM refund_requests WHERE status='succeeded'")['v'] or 0),'waiting_approval':fetch_one("SELECT COUNT(*) c FROM tasks WHERE status='waiting_approval'")['c'],'ticket_by_priority':fetch_all('SELECT priority,COUNT(*) count FROM tickets GROUP BY priority'),'ticket_by_category':fetch_all('SELECT category,COUNT(*) count FROM tickets GROUP BY category')}
@router.get('/evaluation')
def evaluation():
    from app.eval.run_eval import evaluate
    return {'cases':evaluate()}
@router.get('/bad-cases')
def bad_cases():
    rows=fetch_all('SELECT * FROM bad_cases ORDER BY id DESC')
    for r in rows:r['expected_result']=loads(r.pop('expected_result_json','{}'),{});r['fixed']=bool(r['fixed'])
    return rows
@router.post('/bad-cases')
def bad(body:BadCaseCreate): execute('INSERT INTO bad_cases(trace_id,query,error_type,root_cause,expected_result_json) VALUES(?,?,?,?,?)',(body.trace_id,body.query,body.error_type,body.root_cause,dumps(body.expected_result))); return {'status':'created'}
