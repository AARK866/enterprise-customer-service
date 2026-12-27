import { useEffect, useState } from 'react';
import { Alert, Button, Card, Col, Row, Select, Space, Statistic, Table, Tag, Typography, message } from 'antd';
import { api, headers } from '../api/client';

type SLAState = 'overdue' | 'warning' | 'normal' | 'invalid_deadline';
type Overview = Record<SLAState, number> & { active: number; as_of: string; warning_minutes: number };
type QueueTicket = {
  id: string; user_id: string; priority: string; status: string;
  assigned_group: string; sla_due_at: string | null; deadline_utc: string | null;
  sla_state: SLAState; remaining_seconds: number | null;
};
type AlertRow = {
  id: number; ticket_id: string; priority: string; alert_type: 'warning' | 'overdue';
  deadline_utc: string; created_at: string;
};
type Page<T> = { items: T[]; total: number; limit: number; offset: number };

const staffHeaders = headers('agent-demo', 'agent');
const stateLabels: Record<SLAState, string> = {
  overdue: '已超时', warning: '即将超时', normal: '正常', invalid_deadline: '时间待核实',
};
const stateColors: Record<SLAState, string> = {
  overdue: 'error', warning: 'warning', normal: 'success', invalid_deadline: 'default',
};
const priorityColors: Record<string, string> = { P0: 'red', P1: 'volcano', P2: 'orange', P3: 'blue' };
const displayTime = (value: string | null) => value ? new Date(value).toLocaleString() : '—';
const stateTag = (value: SLAState) => <Tag color={stateColors[value]}>{stateLabels[value]}</Tag>;
const formatRemaining = (seconds: number | null) => {
  if (seconds === null) return '—';
  if (seconds === 0) return '已到期';
  const minutes = Math.ceil(Math.abs(seconds) / 60);
  const duration = minutes >= 60 ? `${Math.floor(minutes / 60)} 小时 ${minutes % 60} 分` : `${minutes} 分钟`;
  return seconds < 0 ? `超时 ${duration}` : `剩余 ${duration}`;
};

export default function SLA() {
  const [overview, setOverview] = useState<Overview | null>(null);
  const [queue, setQueue] = useState<Page<QueueTicket> | null>(null);
  const [alerts, setAlerts] = useState<Page<AlertRow> | null>(null);
  const [filter, setFilter] = useState<SLAState>();
  const [queuePage, setQueuePage] = useState(1);
  const [alertPage, setAlertPage] = useState(1);
  const [revision, setRevision] = useState(0);
  const [loading, setLoading] = useState(true);
  const [scanning, setScanning] = useState(false);
  const [error, setError] = useState('');
  const size = 10;

  useEffect(() => {
    const controller = new AbortController();
    const config = { headers: staffHeaders, signal: controller.signal };
    setLoading(true);
    setError('');
    Promise.all([
      api.get<Overview>('/sla/overview', config),
      api.get<Page<QueueTicket>>('/tickets/priority-queue', {
        ...config, params: { state: filter, limit: size, offset: (queuePage - 1) * size },
      }),
      api.get<Page<AlertRow>>('/sla/alerts', {
        ...config, params: { limit: size, offset: (alertPage - 1) * size },
      }),
    ]).then(([stats, tickets, history]) => {
      if (controller.signal.aborted) return;
      setOverview(stats.data);
      setQueue(tickets.data);
      setAlerts(history.data);
      if (queuePage > Math.max(1, Math.ceil(tickets.data.total / size))) setQueuePage(1);
      if (alertPage > Math.max(1, Math.ceil(history.data.total / size))) setAlertPage(1);
    }).catch(() => {
      if (!controller.signal.aborted) {
        setError('SLA 数据加载失败，请确认后端已启动后重试。');
        setOverview(null); setQueue(null); setAlerts(null);
      }
    }).finally(() => {
      if (!controller.signal.aborted) setLoading(false);
    });
    return () => controller.abort();
  }, [filter, queuePage, alertPage, revision]);

  const scan = async () => {
    setScanning(true);
    try {
      const response = await api.post('/sla/scan', null, { headers: staffHeaders });
      const { scanned, created, duplicates } = response.data;
      message.success(`扫描 ${scanned} 张工单，新增 ${created} 条预警，跳过 ${duplicates} 条重复预警`);
      setAlertPage(1);
      setRevision(r => r + 1);
    } catch {
      message.error('扫描失败，请确认后端服务或稍后重试。');
    } finally {
      setScanning(false);
    }
  };

  return <Space direction="vertical" size={16} style={{ width: '100%' }}>
    <Space wrap style={{ width: '100%', justifyContent: 'space-between' }}>
      <Typography.Title level={3} style={{ margin: 0 }}>SLA Center / 工单预警</Typography.Title>
      <Space>
        <Button onClick={() => setRevision(r => r + 1)} disabled={scanning} loading={loading}>刷新</Button>
        <Button type="primary" onClick={() => void scan()} loading={scanning} disabled={loading}>立即扫描</Button>
      </Space>
    </Space>
    <Alert type="info" showIcon message="当前为演示客服身份，仅查看本租户。Worker 启动后每约 60 秒扫描一次；此页面不自动修改工单优先级。" />
    {error && <Alert type="error" showIcon message={error} />}
    <Row gutter={[12, 12]}>
      {([
        ['active', '待处理工单'], ['overdue', '已超时'], ['warning', '即将超时'],
        ['normal', '正常'], ['invalid_deadline', '时间待核实'],
      ] as const).map(([key, label]) =>
        <Col key={key} xs={12} sm={8} xl={4}>
          <Card loading={loading && !overview} size="small">
            <Statistic title={label} value={overview?.[key] ?? '—'}
              valueStyle={{ color: key === 'overdue' ? '#cf1322' : key === 'warning' ? '#d97706' : undefined }} />
          </Card>
        </Col>)}
    </Row>
    <Typography.Text type="secondary">
      预警窗口：{overview?.warning_minutes ?? 10} 分钟；统计时间：{displayTime(overview?.as_of ?? null)}
    </Typography.Text>
    <Card title="优先处理队列" extra={
      <Select<SLAState> allowClear value={filter} placeholder="全部 SLA 状态" style={{ width: 160 }}
        disabled={loading || scanning} options={Object.entries(stateLabels).map(([value, label]) => ({ value: value as SLAState, label }))}
        onChange={value => { setFilter(value); setQueuePage(1); }} />
    }>
      <Typography.Paragraph type="secondary">超时工单优先，其次按 P0 至 P3 和截止时间排序。已解决、已关闭、已取消的工单不进入队列。</Typography.Paragraph>
      <Table<QueueTicket> rowKey="id" loading={loading} dataSource={queue?.items ?? []} scroll={{ x: 850 }}
        pagination={{ current: queuePage, pageSize: size, total: queue?.total ?? 0, showSizeChanger: false, onChange: setQueuePage }}
        columns={[
          { title: '工单编号', dataIndex: 'id', ellipsis: true, width: 180 },
          { title: '客户', dataIndex: 'user_id' },
          { title: '优先级', dataIndex: 'priority', render: v => <Tag color={priorityColors[v]}>{v}</Tag> },
          { title: '状态', dataIndex: 'status', render: v => v === 'open' ? '待受理' : '处理中' },
          { title: 'SLA', dataIndex: 'sla_state', render: stateTag },
          { title: '剩余时间', dataIndex: 'remaining_seconds', render: formatRemaining },
          { title: '截止时间', dataIndex: 'deadline_utc', render: displayTime },
          { title: '处理组', dataIndex: 'assigned_group' },
        ]} />
    </Card>
    <Card title="预警历史">
      <Typography.Paragraph type="secondary">已记录的预警事件会保留；处理完成的工单不再产生新预警。</Typography.Paragraph>
      <Table<AlertRow> rowKey="id" loading={loading} dataSource={alerts?.items ?? []} scroll={{ x: 700 }}
        pagination={{ current: alertPage, pageSize: size, total: alerts?.total ?? 0, showSizeChanger: false, onChange: setAlertPage }}
        columns={[
          { title: '工单编号', dataIndex: 'ticket_id', width: 180, ellipsis: true },
          { title: '预警类型', dataIndex: 'alert_type', render: stateTag },
          { title: '当时优先级', dataIndex: 'priority', render: v => <Tag color={priorityColors[v]}>{v}</Tag> },
          { title: 'SLA 截止时间', dataIndex: 'deadline_utc', render: displayTime },
          { title: '记录时间', dataIndex: 'created_at', render: displayTime },
        ]} />
    </Card>
  </Space>;
}
