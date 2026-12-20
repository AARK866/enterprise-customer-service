import { Alert, Descriptions, Space, Tag, Typography } from 'antd';

export type Assessment = {
  order_id: string;
  amount: number | null;
  policy_version: string;
  eligibility: { eligible: boolean; reason: string; message: string };
  risk: { score: number; risk_level: 'low' | 'medium' | 'high'; reasons: string[] };
  decision: 'auto_refund' | 'human_approval' | 'manual_review' | 'duplicate_blocked';
  approval_chain: string[];
};

const decisionLabels = {
  auto_refund: '可提交模拟退款', human_approval: '需人工审批',
  manual_review: '人工核实，不自动退款', duplicate_blocked: '重复退款已拦截',
};
const riskLabels = { low: '低风险', medium: '中风险', high: '高风险' };
const riskColors = { low: 'green', medium: 'orange', high: 'red' };
const reasons: Record<string, string> = {
  HIGH_AMOUNT: '高金额', VIP_HIGH_VALUE: 'VIP 高价值订单', FREQUENT_REFUNDS: '近期退款较多',
  NEW_ACCOUNT: '新账户', DUPLICATE_REFUND: '已有退款记录', INVALID_AMOUNT: '金额异常',
  INVALID_RECENT_REFUND_COUNT: '退款次数数据无效', INVALID_ACCOUNT_AGE_DAYS: '账户年龄数据无效',
};
const roles: Record<string, string> = { refund_specialist: '退款专员', service_manager: '客服主管' };

export default function RefundAssessment({ assessment, outcome, answer, preview = false }: {
  assessment: Assessment; outcome?: string; answer?: string; preview?: boolean;
}) {
  const a = assessment;
  const summary = outcome === 'refund_submitted' ? '模拟退款已提交'
    : outcome === 'approval_rejected' ? '审批已拒绝'
    : outcome === 'manual_review' ? '转人工核实'
    : outcome === 'duplicate_blocked' ? '重复退款已拦截'
    : decisionLabels[a.decision];
  return <Space direction="vertical" style={{ width: '100%', marginBottom: 12 }}>
    <Alert showIcon type={outcome === 'refund_submitted' ? 'success' : a.decision === 'auto_refund' ? 'info' : 'warning'}
      message={preview ? '只读预检：' + summary : summary}
      description={preview ? '只评估资格及风险，尚未创建退款、工单或审批。' : answer || a.eligibility.message} />
    <Descriptions bordered size="small" column={1}>
      <Descriptions.Item label="订单">{a.order_id}</Descriptions.Item>
      <Descriptions.Item label="订单金额">{a.amount == null ? '无效' : '¥' + a.amount.toFixed(2)}</Descriptions.Item>
      <Descriptions.Item label="自动退款资格"><Tag color={a.eligibility.eligible ? 'green' : 'orange'}>{a.eligibility.eligible ? '通过' : '不通过'}</Tag>{a.eligibility.message}</Descriptions.Item>
      <Descriptions.Item label="风险"><Tag color={riskColors[a.risk.risk_level]}>{riskLabels[a.risk.risk_level]}</Tag>{a.risk.score} / 100</Descriptions.Item>
      <Descriptions.Item label="风险原因">{a.risk.reasons.length ? a.risk.reasons.map(r => <Tag key={r}>{reasons[r] || r}</Tag>) : '无风险命中'}</Descriptions.Item>
      <Descriptions.Item label="当前规则审批链">{a.approval_chain.map(r => roles[r] || r).join(' → ') || '无'}</Descriptions.Item>
      <Descriptions.Item label="规则版本">{a.policy_version}</Descriptions.Item>
    </Descriptions>
    {outcome === 'manual_review' && <Typography.Text type="secondary">人工工单不等于已授权退款。</Typography.Text>}
  </Space>;
}
