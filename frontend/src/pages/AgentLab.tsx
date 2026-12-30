import { useEffect, useRef, useState } from 'react';
import { Alert, Button, Card, Col, Input, Row, Select, Space, Tag, Timeline, Typography, message as toast } from 'antd';
import { api, headers } from '../api/client';
import LogisticsResult from '../components/LogisticsResult';
import GroundedAnswer from '../components/GroundedAnswer';
import RefundAssessment, { type Assessment } from '../components/RefundAssessment';
import ComplaintAssessment, { type Complaint } from '../components/ComplaintAssessment';

export default function AgentLab() {
  const [cases, setCases] = useState<any[]>([]);
  const [caseKey, setCaseKey] = useState('logistics_stale');
  const [user, setUser] = useState('U1001');
  const [text, setText] = useState('订单 O10001 物流两天没更新，到底怎么回事？');
  const [result, setResult] = useState<any>();
  const [preview, setPreview] = useState<Assessment>();
  const [complaintPreview, setComplaintPreview] = useState<Complaint>();
  const [events, setEvents] = useState<any[]>([]);
  const [busy, setBusy] = useState(false);
  const pollTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const request = useRef(0);
  const refundKey = useRef<string | undefined>(undefined);

  function newRequest() {
    refundKey.current = undefined;
    reset();
  }

  useEffect(() => {
    api.get('/mock-cases').then(r => setCases(r.data)).catch(() => toast.error('案例加载失败'));
    return () => { if (pollTimer.current !== null) clearTimeout(pollTimer.current); request.current++; };
  }, []);

  function reset() {
    if (pollTimer.current !== null) clearTimeout(pollTimer.current);
    pollTimer.current = null;
    request.current++;
    setResult(undefined);
    setPreview(undefined);
    setComplaintPreview(undefined);
    setEvents([]);
    setBusy(false);
  }

  function choose(k: string) {
    newRequest();
    setCaseKey(k);
    const c = cases.find(x => x.case_key === k);
    if (c) { setUser(c.user_id); setText(c.message); }
  }

  async function refreshTask(id: string, generation = request.current) {
    try {
      const t = await api.get(`/tasks/${id}`, { headers: headers(user) });
      if (request.current === generation) setResult((old: any) => old?.task_id === id ? { ...old, task: t.data } : old);
    } catch (e: any) { if (request.current === generation) toast.error(e?.response?.data?.detail || '任务加载失败'); }
  }

  async function checkRefund() {
    const orderId = text.toUpperCase().match(/(?<![A-Z0-9])O\d{5}(?![A-Z0-9])/)?.[0];
    if (!orderId) { toast.warning('请输入订单号，例如 O10002'); return; }
    reset();
    const generation = request.current;
    setBusy(true);
    try {
      const r = await api.get(`/orders/${orderId}/refund-assessment`, { headers: headers(user) });
      if (request.current === generation) setPreview(r.data);
    } catch (e: any) {
      if (request.current === generation) toast.error(e?.response?.data?.detail || '预检失败');
    } finally { if (request.current === generation) setBusy(false); }
  }

  async function checkComplaint() {
    const orderId = text.toUpperCase().match(/(?<![A-Z0-9])O\d{5}(?![A-Z0-9])/)?.[0];
    if (!orderId) { toast.warning('请输入订单号，例如 O10005'); return; }
    reset();
    const generation = request.current;
    setBusy(true);
    try {
      const r = await api.post(`/orders/${orderId}/complaint-assessment`, { message: text }, { headers: headers(user) });
      if (request.current === generation) setComplaintPreview(r.data);
    } catch(e:any) {
      if(request.current === generation) toast.error(e?.response?.data?.detail || '投诉预检失败');
    } finally { if(request.current === generation) setBusy(false); }
  }

  async function run() {
    reset();
    const generation = request.current;
    setBusy(true);
    try {
      refundKey.current ??= Array.from(crypto.getRandomValues(new Uint8Array(16)),
        n => n.toString(16).padStart(2, '0')).join('');
      const r = await api.post('/chat', { message: text }, {
        headers: { ...headers(user), 'Idempotency-Key': refundKey.current },
      });
      if (request.current !== generation) return;
      setResult(r.data);
      if (r.data.task_id) {
        const id = r.data.task_id;
        let cursor = 0;
        // Use authenticated JSON polling instead of a native EventSource,
        // which cannot attach the current demo user's request headers.
        const poll = async () => {
          if (request.current !== generation) return;
          try {
            const task = await api.get(`/tasks/${encodeURIComponent(id)}`, { headers: headers(user) });
            const log = await api.get(`/tasks/${encodeURIComponent(id)}/event-log`, {
              headers: headers(user), params: { after: cursor, limit: 100 },
            });
            if (request.current !== generation) return;
            setResult((old:any) => old?.task_id === id ? {...old,task:task.data} : old);
            const batch = log.data as any[];
            if (batch.length) {
              cursor = batch[batch.length - 1].id;
              setEvents(previous => [...previous,...batch.map(e=>({...e,...e.payload}))]);
            }
            if (batch.length === 100 || !['completed','failed'].includes(task.data.status)) {
              pollTimer.current = setTimeout(() => void poll(), 1200);
            }
          } catch(e:any) {
            if (request.current === generation) toast.error(e?.response?.data?.detail || '任务跟踪中断，请重试或刷新结果');
          }
        };
        void poll();
      }
    } catch (e: any) {
      if (request.current === generation) toast.error(e?.response?.data?.detail || String(e));
    } finally { if (request.current === generation) setBusy(false); }
  }

  const taskResult = result?.task?.result;
  return <>
    <Typography.Title level={3}>Customer Service Agent Lab</Typography.Title>
    <Row gutter={16}>
      <Col xs={24} lg={10}>
        <Card title="Mock / 自定义请求">
          <Space direction="vertical" style={{ width: '100%' }}>
            <Select style={{ width: '100%' }} value={caseKey} onChange={choose}
              options={cases.map(x => ({ value: x.case_key, label: x.title }))}/>
            <Select value={user} onChange={u => { newRequest(); setUser(u); }} style={{ width: '100%' }}
              options={['U1001','U1002','U1003','U1004','U1005'].map(x => ({ value: x, label: x }))}/>
            <Input.TextArea rows={7} value={text} onChange={e => { newRequest(); setText(e.target.value); }}/>
            <Button block disabled={busy} onClick={checkRefund}>退款资格预检（只读）</Button>
            <Button block disabled={busy} onClick={checkComplaint}>投诉风险预检（只读）</Button>
            <Button type="primary" block disabled={busy} onClick={run}>运行客服请求</Button>
            <Button block disabled={busy} onClick={newRequest}>开启新请求</Button>
            <Typography.Text type="secondary">退款请求原样重试复用同一任务；开启新请求才生成新的请求 Key。</Typography.Text>
          </Space>
        </Card>
        {preview && <Card title="退款预检" style={{ marginTop: 16 }}>
          <RefundAssessment assessment={preview} preview />
        </Card>}
        {complaintPreview && <Card title="投诉预检" style={{marginTop:16}}>
          <ComplaintAssessment assessment={complaintPreview} preview/>
        </Card>}
        {result && <Card title="结果" style={{ marginTop: 16 }}>
          {result.mode === 'direct_rag' && <GroundedAnswer result={result} user={user}/>}
          {result.intent === 'logistics_query' && result.assessment && <LogisticsResult result={result}/>}
          {taskResult?.complaint_assessment && <ComplaintAssessment assessment={taskResult.complaint_assessment} action={taskResult.complaint_action} ticket={taskResult.ticket} answer={taskResult.answer}/>}
          {taskResult?.assessment && <RefundAssessment assessment={taskResult.assessment} outcome={taskResult.outcome} answer={taskResult.answer}/>}
          {result.task?.status === 'failed' && <Alert type="error" message="任务失败" description={result.task.error}/>}
          {result.idempotent_reuse && <Alert type="info" showIcon message="幂等复用：未创建新任务" style={{ marginBottom: 12 }}/>}
          {taskResult?.refund && <Typography.Paragraph type="secondary">退款单已受理，最新状态请到 Refund Center 查询。</Typography.Paragraph>}
          {result.task_id && <Space style={{ marginBottom: 12 }}>
            <Tag>{result.task?.status || result.status}</Tag>
            <Button onClick={() => refreshTask(result.task_id)}>刷新任务结果</Button>
          </Space>}
          {result.mode==='direct_rag'?<details style={{marginTop:12}}><summary>查看原始响应 JSON</summary>
            <pre style={{whiteSpace:'pre-wrap',overflowWrap:'anywhere'}}>{JSON.stringify(result,null,2)}</pre></details>:
            <pre style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{JSON.stringify(result,null,2)}</pre>}
        </Card>}
      </Col>
      <Col xs={24} lg={14}><Card title="Workflow Timeline">
        <Timeline items={events.map(e => ({ children: <><Tag>{e.event_type}</Tag>{e.node || e.intent || e.status || ''}</> }))}/>
        {events.length === 0 && <Alert type="info" message="退款预检不会创建任务；运行退款请求后由 Worker 执行工作流。"/>}
      </Card></Col>
    </Row>
  </>;
}
