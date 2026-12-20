import { useCallback, useEffect, useState } from 'react';
import { Alert, Button, Descriptions, Input, Modal, Select, Space, Table, Tag, Typography, message } from 'antd';
import { api, headers } from '../api/client';

type Status = 'accepted' | 'processing' | 'succeeded' | 'failed';
type Refund = {
  id: string; order_id: string; user_id: string; amount: number; status: Status;
  external_refund_id: string | null; idempotency_key: string; reason: string | null; created_at: string;
};
const labels: Record<Status, string> = { accepted: '已受理', processing: '处理中', succeeded: '模拟成功', failed: '模拟失败' };
const colors: Record<Status, string> = { accepted: 'blue', processing: 'orange', succeeded: 'green', failed: 'red' };
const staff = headers('support-agent', 'agent');
const showStatus = (status: Status) => <Tag color={colors[status] || 'default'}>{labels[status] || status}</Tag>;

export default function Refunds() {
  const [rows, setRows] = useState<Refund[]>([]);
  const [filter, setFilter] = useState<Status | undefined>();
  const [loading, setLoading] = useState(false);
  const [detail, setDetail] = useState<Refund>();
  const [action, setAction] = useState<{ row: Refund; status: Status }>();
  const [comment, setComment] = useState('');
  const [saving, setSaving] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    try { const r = await api.get('/refunds', { headers: staff, params: { status: filter } }); setRows(r.data); }
    catch { message.error('退款列表加载失败'); }
    finally { setLoading(false); }
  }, [filter]);
  useEffect(() => { void load(); }, [load]);

  async function view(id: string) {
    try { const r = await api.get(`/refunds/${id}`, { headers: staff }); setDetail(r.data); }
    catch (e: any) { message.error(e?.response?.data?.detail || '详情加载失败'); }
  }
  function choose(row: Refund, status: Status) { setAction({ row, status }); setComment(''); }
  async function save() {
    if (!action) return;
    if (action.status === 'failed' && !comment.trim()) { message.warning('请输入模拟失败原因'); return; }
    setSaving(true);
    try {
      const r = await api.patch(`/refunds/${action.row.id}/status`, {
        expected_status: action.row.status, status: action.status, comment,
      }, { headers: staff });
      message.success(r.data.changed ? '模拟状态已更新' : '重复操作，状态未重复更新');
      setAction(undefined);
      if (detail?.id === action.row.id) setDetail(r.data.refund);
      await load();
    } catch (e: any) { message.error(e?.response?.data?.detail || '状态更新失败'); await load(); }
    finally { setSaving(false); }
  }

  return <>
    <Typography.Title level={3}>Refund Center</Typography.Title>
    <Alert type="info" showIcon message="本地模拟退款：状态操作不会发起真实资金转账。" style={{ marginBottom: 16 }}/>
    <Space wrap style={{ marginBottom: 16 }}>
      <Select allowClear placeholder="全部退款状态" value={filter} onChange={setFilter} style={{ width: 180 }}
        options={Object.entries(labels).map(([value,label]) => ({value,label}))}/>
      <Button onClick={load} loading={loading}>刷新</Button>
    </Space>
    <Table<Refund> rowKey="id" loading={loading} dataSource={rows} scroll={{ x: 1050 }}
      columns={[
        {title:'退款单',dataIndex:'id',render:(id:string)=><Button type="link" onClick={()=>view(id)}>{id}</Button>},
        {title:'订单',dataIndex:'order_id'},
        {title:'用户',dataIndex:'user_id'},
        {title:'金额',dataIndex:'amount',render:(amount:number)=>'¥'+amount.toFixed(2)},
        {title:'模拟退款号',dataIndex:'external_refund_id'},
        {title:'状态',dataIndex:'status',render:showStatus},
        {title:'操作',render:(_,row)=><Space wrap>
          {row.status==='accepted' && <Button onClick={()=>choose(row,'processing')}>开始处理</Button>}
          {row.status==='processing' && <>
            <Button type="primary" onClick={()=>choose(row,'succeeded')}>模拟成功</Button>
            <Button danger onClick={()=>choose(row,'failed')}>模拟失败</Button>
          </>}
          <Button onClick={()=>view(row.id)}>详情</Button>
        </Space>},
      ]}/>
    <Modal title="退款详情" open={!!detail} onCancel={()=>setDetail(undefined)} footer={null}>
      {detail && <Descriptions bordered column={1} size="small">
        <Descriptions.Item label="退款单">{detail.id}</Descriptions.Item>
        <Descriptions.Item label="订单">{detail.order_id}</Descriptions.Item>
        <Descriptions.Item label="状态">{showStatus(detail.status)}</Descriptions.Item>
        <Descriptions.Item label="金额">¥{detail.amount.toFixed(2)}</Descriptions.Item>
        <Descriptions.Item label="模拟退款号">{detail.external_refund_id || '-'}</Descriptions.Item>
        <Descriptions.Item label="业务幂等 Key">{detail.idempotency_key}</Descriptions.Item>
        <Descriptions.Item label="受理原因">{detail.reason || '-'}</Descriptions.Item>
        <Descriptions.Item label="创建时间">{detail.created_at}</Descriptions.Item>
      </Descriptions>}
    </Modal>
    <Modal title="确认模拟退款状态" open={!!action} onCancel={()=>!saving && setAction(undefined)}
      onOk={save} confirmLoading={saving} okText="确认" cancelText="取消">
      {action && <>
        <p>{action.row.id}：{labels[action.row.status]} → {labels[action.status]}</p>
        <Input.TextArea rows={3} maxLength={500} value={comment} onChange={e=>setComment(e.target.value)}
          placeholder={action.status==='failed'?'请输入模拟失败原因（必填）':'备注（选填）'}/>
      </>}
    </Modal>
  </>;
}
