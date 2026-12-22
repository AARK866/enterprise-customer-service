import { Alert, Descriptions, Space, Tag, Typography } from 'antd';

export type Complaint = {
  order_id: string | null; policy_version: string; score: number;
  risk_level: 'critical'|'high'|'medium'|'low'; recommended_priority: 'P0'|'P1'|'P2'|'P3';
  assigned_group: string; sla_minutes: number; reasons: string[];
};
const risk = {critical:'紧急',high:'高风险',medium:'中风险',low:'普通'};
const color = {P0:'red',P1:'volcano',P2:'orange',P3:'blue'};
const reasons:Record<string,string> = {
  VIP_CUSTOMER:'VIP 客户', REPEAT_COMPLAINT_HISTORY:'历史投诉次数较多',
  STRONG_COMPLAINT_LANGUAGE:'强投诉语言', VERIFIED_LOGISTICS_ANOMALY:'数据库确认物流异常',
  REPORTED_SAFETY_CONCERN:'用户报告安全隐患（待人工核实）',
};
export default function ComplaintAssessment({assessment:a,action,ticket,answer,preview=false}:{
  assessment:Complaint; action?:string; ticket?:{id:string;priority:string;sla_due_at:string};
  answer?:string; preview?:boolean;
}) {
  const actionText:Record<string,string>={created:'已创建投诉工单',escalated:'已升级原工单',reused:'已复用原工单'};
  return <Space direction="vertical" style={{width:'100%',marginBottom:12}}>
    <Alert showIcon type={a.recommended_priority==='P0'||a.recommended_priority==='P1'?'warning':'info'}
      message={preview?'只读投诉预检：'+risk[a.risk_level]:actionText[action||'']||'投诉评估完成'}
      description={preview?'预检不会创建或升级工单。':answer}/>
    <Descriptions size="small" bordered column={1}>
      <Descriptions.Item label="订单">{a.order_id||'未关联'}</Descriptions.Item>
      <Descriptions.Item label="风险评分">{a.score} / 100</Descriptions.Item>
      <Descriptions.Item label="建议优先级"><Tag color={color[a.recommended_priority]}>{a.recommended_priority}</Tag>{risk[a.risk_level]}</Descriptions.Item>
      <Descriptions.Item label="命中规则">{a.reasons.length?a.reasons.map(x=><Tag key={x}>{reasons[x]||x}</Tag>):'无额外风险命中'}</Descriptions.Item>
      <Descriptions.Item label="处理组">{a.assigned_group}</Descriptions.Item>
      <Descriptions.Item label="规则 SLA">{a.sla_minutes} 分钟</Descriptions.Item>
      {ticket && <>
        <Descriptions.Item label="工单">{ticket.id}</Descriptions.Item>
        <Descriptions.Item label="当前工单优先级">{ticket.priority}</Descriptions.Item>
        <Descriptions.Item label="实际 SLA 截止时间">{ticket.sla_due_at}</Descriptions.Item>
      </>}
      <Descriptions.Item label="规则版本">{a.policy_version}</Descriptions.Item>
    </Descriptions>
    {a.reasons.includes('REPORTED_SAFETY_CONCERN')&&<Typography.Text type="warning">安全隐患为用户报告，需人工优先核实。</Typography.Text>}
  </Space>;
}
