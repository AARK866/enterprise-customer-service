import { Alert, Descriptions, Tag, Typography } from 'antd';

type Classification = 'normal' | 'abnormal' | 'not_shipped' | 'delivered' | 'unknown';
type Result = {
  order_id: string;
  tracking_no: string | null;
  logistics: { last_event: string | null; last_update_hours: number | null; updated_at: string | null } | null;
  assessment: { classification: Classification; message: string; reason_code: string; threshold_hours: number };
  ticket: { id: string; priority: string; assigned_group: string; status: string } | null;
  ticket_created: boolean;
  answer: string;
};

const labels: Record<Classification, string> = {
  normal: '运输正常',
  abnormal: '物流异常',
  not_shipped: '尚未发货',
  delivered: '已签收',
  unknown: '状态待确认',
};

export default function LogisticsResult({ result }: { result: Result }) {
  const a = result.assessment;
  return <>
    <Alert
      showIcon
      type={a.classification === 'abnormal' ? 'warning' : a.classification === 'unknown' ? 'info' : 'success'}
      message={labels[a.classification]}
      description={a.message}
      style={{ marginBottom: 12 }}
    />
    <Descriptions size="small" column={1} bordered>
      <Descriptions.Item label="订单号">{result.order_id}</Descriptions.Item>
      <Descriptions.Item label="运单号">{result.tracking_no || '暂无'}</Descriptions.Item>
      <Descriptions.Item label="最后物流节点">{result.logistics?.last_event || '暂无'}</Descriptions.Item>
      <Descriptions.Item label="距上次更新">{result.logistics?.last_update_hours == null ? '未知' : result.logistics.last_update_hours + ' 小时'}</Descriptions.Item>
      <Descriptions.Item label="记录更新时间">{result.logistics?.updated_at || '暂无'}</Descriptions.Item>
      <Descriptions.Item label="运输停滞阈值">{a.threshold_hours} 小时</Descriptions.Item>
      <Descriptions.Item label="工单处理">
        {result.ticket ? <><Tag color={result.ticket_created ? 'orange' : 'blue'}>{result.ticket_created ? '已创建' : '已复用'}</Tag>{result.ticket.id}<div>{result.ticket.priority} · {result.ticket.assigned_group} · {result.ticket.status}</div></> : '未自动创建工单'}
      </Descriptions.Item>
    </Descriptions>
    <Typography.Paragraph style={{ marginTop: 12 }}>{result.answer}</Typography.Paragraph>
  </>;
}
