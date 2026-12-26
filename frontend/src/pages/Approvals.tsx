import { useEffect, useState } from 'react';
import { Alert, Button, Card, Input, Modal, Select, Space, Table, Tag, Typography, message } from 'antd';
import { api, headers } from '../api/client';

type ReviewRole = 'agent' | 'refund_specialist' | 'service_manager';
type ApprovalStatus = 'pending' | 'approved' | 'rejected' | 'cancelled';
type Decision = 'approved' | 'rejected';
type Approval = {
  id: string; task_id: string; order_id: string; requester_user_id: string;
  approver_role: string; sequence_no: number; status: ApprovalStatus;
  amount: number | null; risk_level: string | null; risk_reasons: string[]; task_status: string;
  approver_user_id: string | null; decided_by_role: string | null; comment: string | null;
  can_decide: boolean; blocked_reason: string | null;
};

const identities: Record<ReviewRole, { user: string; label: string }> = {
  agent: {user: 'support-agent', label: '普通客服（只读）'},
  refund_specialist: {user: 'refund-specialist-demo', label: '退款专员'},
  service_manager: {user: 'service-manager-demo', label: '客服主管'},
};
const labels: Record<string, string> = {
  pending: '待审批', approved: '已通过', rejected: '已拒绝', cancelled: '已取消',
  waiting_approval: '等待审批', resume_pending: '等待恢复', running: '运行中', completed: '已完成', failed: '失败',
  refund_specialist: '退款专员', service_manager: '客服主管', agent: '普通客服',
};
const blocks: Record<string, string> = {
  APPROVER_ROLE_REQUIRED: '需要指定审批角色', SELF_APPROVAL_FORBIDDEN: '不能审批自己的申请',
  APPROVAL_NOT_PENDING: '审批已结束', PREVIOUS_APPROVAL_REQUIRED: '等待前置审批',
  DISTINCT_APPROVER_REQUIRED: '需要不同审批人', APPROVER_ID_MISMATCH: '审批身份不匹配',
};
const colors: Record<ApprovalStatus, string> = {pending:'warning', approved:'success', rejected:'error', cancelled:'default'};
function errorText(error: any) {
  const detail = error?.response?.data?.detail;
  return typeof detail === 'string' ? (blocks[detail] || detail) : '操作失败，请检查服务或刷新后重试';
}

export default function Approvals() {
  const [role, setRole] = useState<ReviewRole>('refund_specialist');
  const [status, setStatus] = useState<ApprovalStatus>();
  const [onlyMine,setOnlyMine] = useState(false);
  const [rows,setRows] = useState<Approval[]>([]);
  const [revision,setRevision] = useState(0);
  const [loading,setLoading] = useState(true);
  const [error,setError] = useState('');
  const [draft,setDraft] = useState<{ row: Approval; decision: Decision } | null>(null);
  const [comment,setComment] = useState('');
  const [saving,setSaving] = useState(false);
  const identity = identities[role];

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true); setError(''); setRows([]);
    api.get<Approval[]>('/approvals', {
      headers: headers(identity.user,role), params:{status,actionable:onlyMine}, signal:controller.signal,
    }).then(r => { if (!controller.signal.aborted) setRows(r.data); })
      .catch(e => { if (!controller.signal.aborted) setError(errorText(e)); })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  },[role,status,onlyMine,revision,identity.user]);

  function open(row: Approval, decision: Decision) {
    setComment(''); setDraft({row,decision});
  }
  async function decide() {
    if (!draft || saving || !comment.trim()) return;
    setSaving(true);
    try {
      const r = await api.post(`/approvals/${encodeURIComponent(draft.row.id)}/decision`,
        {status:draft.decision,comment:comment.trim()}, {headers:headers(identity.user,role)});
      message.success(r.data.task_status === 'resume_pending' ? '审批已记录，任务等待 Worker 恢复' : '审批已记录，等待下一审批');
      setDraft(null); setRevision(v => v + 1);
    } catch(e:any) {
      message.error(errorText(e));
      if ([403,404,409].includes(e?.response?.status)) { setDraft(null); setRevision(v=>v+1); }
    } finally { setSaving(false); }
  }

  return <Space direction="vertical" size={16} style={{width:'100%'}}>
    <Space wrap style={{width:'100%',justifyContent:'space-between'}}>
      <Typography.Title level={3} style={{margin:0}}>Human Review / 人工审批</Typography.Title>
      <Button loading={loading} disabled={saving} onClick={()=>setRevision(v=>v+1)}>刷新</Button>
    </Space>
    <Alert type="info" showIcon message="演示角色：中风险由退款专员审批，高风险还需由另一个客服主管审批。审批通过不代表退款成功，Worker 会重新检查条件。" />
    <Card size="small">
      <Space wrap>
        <Typography.Text>当前审批角色</Typography.Text>
        <Select<ReviewRole> value={role} disabled={!!draft || saving} style={{width:180}}
          onChange={value=>{setRole(value);setOnlyMine(false);}} options={Object.entries(identities)
            .map(([value,x])=>({value:value as ReviewRole,label:x.label}))}/>
        <Typography.Text type="secondary">{identity.user}</Typography.Text>
        <Select<ApprovalStatus> allowClear placeholder="全部审批状态" value={status} style={{width:150}}
          onChange={setStatus} options={(['pending','approved','rejected','cancelled'] as ApprovalStatus[])
            .map(value=>({value,label:labels[value]}))}/>
        <Button type={onlyMine?'primary':'default'} onClick={()=>setOnlyMine(v=>!v)}>{onlyMine?'查看全部':'只看我可审批'}</Button>
      </Space>
    </Card>
    {error && <Alert type="error" showIcon message={error}/>}
    <Table<Approval> rowKey="id" loading={loading} dataSource={rows} scroll={{x:1050}}
      pagination={{pageSize:10}} expandable={{expandedRowRender:r=><Space direction="vertical">
        <Typography.Text>审批编号：{r.id}</Typography.Text>
        <Typography.Text>任务编号：{r.task_id}</Typography.Text>
        <Typography.Text>审批人：{r.approver_user_id || '—'} / {labels[r.decided_by_role || ''] || r.decided_by_role || '—'}</Typography.Text>
        <Typography.Text>审批意见：{r.comment || '—'}</Typography.Text>
        <Typography.Text>任务当前风险命中：{r.risk_reasons.join('、') || '—'}</Typography.Text>
        {r.status==='approved'&&!r.decided_by_role&&<Alert type="warning" message="旧版审批记录缺少角色凭证，不能直接授权退款。"/>}
      </Space>}}
      columns={[
        {title:'订单',dataIndex:'order_id'}, {title:'申请人',dataIndex:'requester_user_id'},
        {title:'评估金额（元）',dataIndex:'amount',render:v=>v==null?'—':Number(v).toFixed(2)},
        {title:'任务风险',dataIndex:'risk_level',render:v=>v?<Tag color={v==='high'?'red':v==='medium'?'orange':'green'}>{v==='high'?'高':v==='medium'?'中':v==='low'?'低':v}</Tag>:'—'},
        {title:'审批顺序',dataIndex:'sequence_no'},
        {title:'所需角色',dataIndex:'approver_role',render:v=>labels[v]||v},
        {title:'审批状态',dataIndex:'status',render:(v:ApprovalStatus)=><Tag color={colors[v]}>{labels[v]}</Tag>},
        {title:'任务状态',dataIndex:'task_status',render:v=>labels[v]||v},
        {title:'操作',width:240,render:(_,r)=>r.can_decide
          ? <Space><Button type="primary" size="small" disabled={saving||loading} onClick={()=>open(r,'approved')}>通过</Button>
              <Button danger size="small" disabled={saving||loading} onClick={()=>open(r,'rejected')}>拒绝</Button></Space>
          : <Typography.Text type="secondary">{r.status==='pending' ? blocks[r.blocked_reason||'']||'暂不可操作' : '—'}</Typography.Text>},
      ]}/>
    <Modal title={draft?.decision==='approved'?'确认通过审批':'确认拒绝审批'} open={!!draft}
      onCancel={()=>{if(!saving)setDraft(null);}} onOk={()=>void decide()} confirmLoading={saving}
      okButtonProps={{disabled:!comment.trim(),danger:draft?.decision==='rejected'}}>
      <Space direction="vertical" style={{width:'100%'}}>
        <Typography.Text>订单 {draft?.row.order_id} · 第 {draft?.row.sequence_no} 级审批</Typography.Text>
        <Input.TextArea value={comment} onChange={e=>setComment(e.target.value)} maxLength={500}
          rows={4} showCount placeholder="请填写审批意见（必填）" disabled={saving}/>
      </Space>
    </Modal>
  </Space>;
}
