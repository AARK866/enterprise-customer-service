import { useEffect, useRef, useState } from 'react';
import {
  Alert,
  Button,
  Descriptions,
  Form,
  Input,
  Modal,
  Select,
  Space,
  Table,
  Tag,
  Typography,
  message as toast,
} from 'antd';
import { api, headers } from '../api/client';

type TicketFormValues = { order_id?: string; category: string; description: string };
type Ticket = {
  id: string;
  tenant_id: string;
  user_id: string;
  order_id: string | null;
  category: string;
  priority: string;
  status: string;
  description: string;
  assigned_group: string;
  sla_due_at: string;
  source: string;
  created_at: string;
};

const categoryOptions = [
  { value: 'after_sales', label: '售后问题' },
  { value: 'logistics_abnormal', label: '物流异常' },
  { value: 'complaint', label: '投诉建议' },
  { value: 'refund_review', label: '退款审核' },
  { value: 'refund_duplicate', label: '重复退款' },
  { value: 'payment_issue', label: '支付问题' },
  { value: 'other', label: '其他问题' },
];
const priorityColor: Record<string, string> = { P0: 'red', P1: 'volcano', P2: 'orange', P3: 'blue' };
const statusLabel: Record<string, string> = {
  open: '待受理', in_progress: '处理中', resolved: '已解决', closed: '已关闭', cancelled: '已取消',
};

const nextStatus: Record<string, string> = {
  open: 'in_progress', in_progress: 'resolved', resolved: 'closed',
};
const actionLabel: Record<string, string> = {
  open: '受理工单', in_progress: '标记已解决', resolved: '关闭工单',
};

export default function Tickets() {
  const [data, setData] = useState<Ticket[]>([]);
  const [loading, setLoading] = useState(false);
  const [visible, setVisible] = useState(false);
  const [detailVisible, setDetailVisible] = useState(false);
  const [detail, setDetail] = useState<Ticket | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [user, setUser] = useState('U1001');
  const [role, setRole] = useState<'customer' | 'agent'>('customer');
  const [changing, setChanging] = useState(false);
  const [escalationPriority, setEscalationPriority] = useState<string>();
  const [escalationReason, setEscalationReason] = useState('');
  const [escalating, setEscalating] = useState(false);
  const manualEscalation = role === 'agent' && detail?.category === 'complaint'
    && ['open','in_progress'].includes(detail.status) && ['P1','P2','P3'].includes(detail.priority);
  const listRequest = useRef(0);
  const detailRequest = useRef(0);
  const requestHeaders = role === 'agent' ? headers('agent-demo', 'agent') : headers(user);
  const clearDetail = () => {
    detailRequest.current += 1;
    setDetailVisible(false);
    setDetail(null);
    setDetailLoading(false);
    setEscalationPriority(undefined);
    setEscalationReason('');
  };
  const [statusFilter, setStatusFilter] = useState<string | undefined>();
  const [priorityFilter, setPriorityFilter] = useState<string | undefined>();
  const [form] = Form.useForm<TicketFormValues>();

  const load = async () => {
    const request = ++listRequest.current;
    setLoading(true);
    try {
      const result = await api.get('/tickets', {
        headers: requestHeaders,
        params: { status: statusFilter, priority: priorityFilter, limit: 100 },
      });
      if (request === listRequest.current) setData(result.data);
    } catch (error: any) {
      if (request === listRequest.current) {
        setData([]);
        toast.error(error?.response?.data?.detail || '工单列表加载失败');
      }
    } finally {
      if (request === listRequest.current) setLoading(false);
    }
  };

  useEffect(() => {
    void load();
    return () => { listRequest.current += 1; };
  }, [user, role, statusFilter, priorityFilter]);

  const switchIdentity = () => {
    listRequest.current += 1;
    setData([]);
    clearDetail();
  };

  const openDetail = async (ticket: Ticket) => {
    const request = ++detailRequest.current;
    setDetailVisible(true);
    setDetailLoading(true);
    setDetail(null);
    try {
      const result = await api.get(`/tickets/${encodeURIComponent(ticket.id)}`, { headers: requestHeaders });
      if (request === detailRequest.current) setDetail(result.data);
    } catch (error: any) {
      if (request === detailRequest.current) {
        setDetailVisible(false);
        toast.error(error?.response?.data?.detail || '工单详情加载失败');
      }
    } finally {
      if (request === detailRequest.current) setDetailLoading(false);
    }
  };

  const submit = async (values: TicketFormValues) => {
    setSubmitting(true);
    try {
      const result = await api.post('/tickets', { ...values, order_id: values.order_id?.trim() || null }, { headers: requestHeaders });
      toast.success(result.data.created ? '工单创建成功' : '已存在相同的未完成工单，已返回原工单');
      setVisible(false);
      form.resetFields();
      await load();
    } catch (error: any) {
      toast.error(error?.response?.data?.detail || '工单创建失败');
    } finally {
      setSubmitting(false);
    }
  };

  const advanceStatus = async () => {
    if (!detail || role !== 'agent' || !nextStatus[detail.status] || changing || escalating) return;
    setChanging(true);
    try {
      const result = await api.patch(`/tickets/${encodeURIComponent(detail.id)}/status`, {
        expected_status: detail.status,
        status: nextStatus[detail.status],
      }, { headers: requestHeaders });
      setDetail(result.data.ticket);
      toast.success(result.data.changed ? '工单状态已更新' : '工单已处于目标状态');
      await load();
    } catch (error: any) {
      if (error?.response?.status === 409) {
        toast.warning('工单状态发生冲突，已尝试重新加载，请确认后再操作。');
        await openDetail(detail);
        await load();
      } else {
        toast.error(error?.response?.data?.detail || '工单状态更新失败');
      }
    } finally {
      setChanging(false);
    }
  };

  const applyEscalation = async () => {
    if (!detail || !escalationPriority || !escalationReason.trim() || !manualEscalation || changing || escalating) return;
    setEscalating(true);
    try {
      const result = await api.patch(`/tickets/${encodeURIComponent(detail.id)}/priority`, {
        expected_priority: detail.priority, priority: escalationPriority, reason: escalationReason.trim(),
      }, { headers: requestHeaders });
      setDetail(result.data.ticket);
      setEscalationPriority(undefined);
      setEscalationReason('');
      toast.success(result.data.changed ? '投诉工单已升级' : '工单已处于目标优先级');
      await load();
    } catch(e:any) {
      toast.error(e?.response?.data?.detail || '升级失败');
      if(e?.response?.status===409) { await openDetail(detail); await load(); }
    } finally { setEscalating(false); }
  };

  return (
    <>
      <Space style={{ width: '100%', justifyContent: 'space-between', marginBottom: 16 }} wrap>
        <Typography.Title level={3} style={{ margin: 0 }}>Ticket Center / 工单中心</Typography.Title>
        <Space wrap>
          <Typography.Text>演示角色</Typography.Text>
          <Select
            value={role}
            onChange={(value: 'customer' | 'agent') => { switchIdentity(); setRole(value); }}
            disabled={visible || detailVisible || submitting || changing || escalating}
            options={[{ value: 'customer', label: '客户' }, { value: 'agent', label: '客服' }]}
            style={{ width: 100 }}
          />
          {role === 'customer' && <>
          <Select
            value={user}
            onChange={(value) => { switchIdentity(); setUser(value); }}
            disabled={visible || detailVisible || submitting || changing || escalating}
            style={{ width: 120 }}
            options={['U1001', 'U1002', 'U1003', 'U1004', 'U1005'].map((value) => ({ value, label: value }))}
          />
          <Button type="primary" onClick={() => setVisible(true)}>创建售后工单</Button>
          </>}
        </Space>
      </Space>

      <Alert
        type="info"
        showIcon
        style={{ marginBottom: 16 }}
        message="本地演示：客户仅查看自己的工单，客服可处理本租户工单。身份来自演示请求头，不是生产认证。"
      />

      <Space style={{ marginBottom: 16 }} wrap>
        <Select
          allowClear
          placeholder="按工单状态筛选"
          style={{ width: 160 }}
          value={statusFilter}
          onChange={setStatusFilter}
          options={[
            { value: 'open', label: '待受理' },
            { value: 'in_progress', label: '处理中' },
            { value: 'resolved', label: '已解决' },
            { value: 'closed', label: '已关闭' },
            { value: 'cancelled', label: '已取消' },
          ]}
        />
        <Select
          allowClear
          placeholder="按优先级筛选"
          style={{ width: 160 }}
          value={priorityFilter}
          onChange={setPriorityFilter}
          options={['P0', 'P1', 'P2', 'P3'].map((value) => ({ value, label: value }))}
        />
        <Button onClick={() => { setStatusFilter(undefined); setPriorityFilter(undefined); }}>重置筛选</Button>
      </Space>

      <Table<Ticket>
        rowKey="id"
        loading={loading}
        dataSource={data}
        scroll={{ x: 1100 }}
        pagination={{ pageSize: 10, showSizeChanger: true }}
        columns={[
          { title: '工单编号', dataIndex: 'id', width: 190, ellipsis: true },
          { title: '客户', dataIndex: 'user_id', width: 100 },
          { title: '订单', dataIndex: 'order_id', width: 110, render: (value) => value || '-' },
          { title: '分类', dataIndex: 'category', width: 140 },
          { title: '优先级', dataIndex: 'priority', width: 100, render: (value) => <Tag color={priorityColor[value] || 'default'}>{value}</Tag> },
          { title: '处理组', dataIndex: 'assigned_group', width: 150 },
          { title: '状态', dataIndex: 'status', width: 110, render: (value) => <Tag color={value === 'open' ? 'warning' : value === 'in_progress' ? 'processing' : value === 'resolved' ? 'success' : 'default'}>{statusLabel[value] || value}</Tag> },
          { title: 'SLA 截止时间', dataIndex: 'sla_due_at', width: 190 },
          { title: '操作', key: 'action', fixed: 'right', width: 100, render: (_, record) => <Button type="link" onClick={() => void openDetail(record)}>查看详情</Button> },
        ]}
      />

      <Modal
        title="创建售后工单"
        open={visible}
        onCancel={() => { if (!submitting) setVisible(false); }}
        onOk={() => form.submit()}
        confirmLoading={submitting}
        destroyOnHidden
      >
        <Form form={form} layout="vertical" initialValues={{ category: 'after_sales' }} onFinish={submit}>
          <Form.Item
            name="order_id"
            label="关联订单（可选）"
            rules={[{ pattern: /^O\d{5}$/, message: '订单号格式应为 O10001' }]}
          >
            <Input placeholder="例如 O10001；不关联订单可留空" maxLength={6} />
          </Form.Item>
          <Form.Item name="category" label="问题分类" rules={[{ required: true, message: '请选择问题分类' }]}>
            <Select options={categoryOptions} />
          </Form.Item>
          <Form.Item
            name="description"
            label="问题描述"
            rules={[{ required: true, min: 5, max: 1000, whitespace: true, message: '请填写 5 到 1000 个字符的问题描述' }]}
          >
            <Input.TextArea rows={4} maxLength={1000} showCount placeholder="请描述遇到的问题和希望获得的帮助" />
          </Form.Item>
        </Form>
      </Modal>

      <Modal
        title="工单详情"
        open={detailVisible}
        onCancel={() => { if (!changing && !escalating) clearDetail(); }}
        footer={
          <Space>
            <Button disabled={changing || escalating} onClick={clearDetail}>关闭</Button>
            {role === 'agent' && detail && nextStatus[detail.status] && (
              <Button type="primary" disabled={detailLoading || escalating} loading={changing} onClick={() => void advanceStatus()}>
                {actionLabel[detail.status]}
              </Button>
            )}
          </Space>
        }
        width={680}
      >
        {detailLoading ? <Typography.Text>正在加载工单详情...</Typography.Text> : null}
        {detail ? (
          <Descriptions bordered column={1} size="small">
            <Descriptions.Item label="工单编号">{detail.id}</Descriptions.Item>
            <Descriptions.Item label="关联订单">{detail.order_id || '未关联订单'}</Descriptions.Item>
            <Descriptions.Item label="工单分类">{detail.category}</Descriptions.Item>
            <Descriptions.Item label="优先级"><Tag color={priorityColor[detail.priority] || 'default'}>{detail.priority}</Tag></Descriptions.Item>
            <Descriptions.Item label="当前状态">{statusLabel[detail.status] || detail.status}</Descriptions.Item>
            <Descriptions.Item label="处理组">{detail.assigned_group}</Descriptions.Item>
            <Descriptions.Item label="SLA 截止时间">{detail.sla_due_at}</Descriptions.Item>
            <Descriptions.Item label="创建时间">{detail.created_at}</Descriptions.Item>
            <Descriptions.Item label="问题描述">{detail.description}</Descriptions.Item>
          </Descriptions>
        ) : null}
        {manualEscalation && detail && <Space direction="vertical" style={{width:'100%',marginTop:16}}>
          <Typography.Text strong>投诉优先级升级（仅客服）</Typography.Text>
          <Select placeholder="选择更高优先级" style={{width:'100%'}} value={escalationPriority}
            onChange={setEscalationPriority} disabled={changing||escalating}
            options={['P0','P1','P2','P3'].slice(0,Number(detail.priority.slice(1))).map(value=>({value,label:value}))}/>
          <Input.TextArea value={escalationReason} onChange={e=>setEscalationReason(e.target.value)}
            placeholder="填写升级原因" maxLength={500} rows={2} disabled={changing||escalating}/>
          <Button type="primary" danger onClick={applyEscalation} loading={escalating}
            disabled={changing||!escalationPriority||!escalationReason.trim()}>确认升级</Button>
        </Space>}
      </Modal>
    </>
  );
}
