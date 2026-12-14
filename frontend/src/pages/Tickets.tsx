import { useEffect, useState } from 'react';
import { Alert, Button, Form, Input, Modal, Select, Space, Table, Tag, Typography, message as toast } from 'antd';
import { api, headers } from '../api/client';

type TicketFormValues = { order_id?: string; category: string; description: string };

const categoryOptions = [
  { value: 'after_sales', label: '售后问题' },
  { value: 'logistics_abnormal', label: '物流异常' },
  { value: 'complaint', label: '投诉建议' },
  { value: 'refund_review', label: '退款审核' },
  { value: 'refund_duplicate', label: '重复退款' },
  { value: 'payment_issue', label: '支付问题' },
  { value: 'other', label: '其他问题' },
];

export default function Tickets() {
  const [data, setData] = useState<any[]>([]);
  const [loading, setLoading] = useState(false);
  const [visible, setVisible] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [user, setUser] = useState('U1001');
  const [form] = Form.useForm<TicketFormValues>();

  const load = async () => {
    setLoading(true);
    try {
      const result = await api.get('/tickets');
      setData(result.data);
    } catch (error: any) {
      toast.error(error?.response?.data?.detail || '工单列表加载失败');
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => { void load(); }, []);

  const submit = async (values: TicketFormValues) => {
    setSubmitting(true);
    try {
      const result = await api.post('/tickets', values, { headers: headers(user) });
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

  return (
    <>
      <Space style={{ width: '100%', justifyContent: 'space-between', marginBottom: 16 }}>
        <Typography.Title level={3} style={{ margin: 0 }}>Ticket Center / 工单中心</Typography.Title>
        <Button type="primary" onClick={() => setVisible(true)}>创建售后工单</Button>
      </Space>
      <Alert
        type="info"
        showIcon
        style={{ marginBottom: 16 }}
        message="当前为本地演示身份。创建工单时选择演示客户，系统会校验该客户是否拥有所填写的订单。"
      />
      <Table
        rowKey="id"
        loading={loading}
        dataSource={data}
        columns={[
          { title: 'Ticket', dataIndex: 'id' },
          { title: '用户', dataIndex: 'user_id' },
          { title: '订单', dataIndex: 'order_id', render: (value) => value || '-' },
          { title: '分类', dataIndex: 'category' },
          { title: '优先级', dataIndex: 'priority', render: (value) => <Tag color={value === 'P1' ? 'red' : value === 'P2' ? 'orange' : 'blue'}>{value}</Tag> },
          { title: 'SLA', dataIndex: 'sla_due_at' },
          { title: '处理组', dataIndex: 'assigned_group' },
          { title: '状态', dataIndex: 'status' },
        ]}
      />
      <Modal
        title="创建售后工单"
        open={visible}
        onCancel={() => setVisible(false)}
        onOk={() => form.submit()}
        confirmLoading={submitting}
        destroyOnHidden
      >
        <Form
          form={form}
          layout="vertical"
          initialValues={{ category: 'after_sales' }}
          onFinish={submit}
        >
          <Form.Item label="演示客户">
            <Select
              value={user}
              onChange={setUser}
              options={['U1001', 'U1002', 'U1003', 'U1004', 'U1005'].map((value) => ({ value, label: value }))}
            />
          </Form.Item>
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
    </>
  );
}
