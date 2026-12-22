# Day 08｜投诉识别、风险分级与工单升级处理

## 目标

在 Day 07 的退款闭环基础上，将投诉识别从简单的 VIP 判断扩展为可解释规则、异步工作流和工单升级机制，保留原有工单、退款、物流功能。

## 意图规则

明确投诉（投诉、举报、曝光、12315、找主管、转人工）或安全隐患报告（起火、冒烟、触电、爆炸、受伤、安全隐患）优先于退款词汇。例如“订单 O10002 我要投诉，帮我退款”走投诉分支，不自动退款。退款意图仍优先于单纯的强烈不满词汇。

仅示范简单前缀否定处理，例如“不投诉，只要退款”。关键词并非完整语义识别；实际产品需要语义评测和人工校验。用户报告的安全隐患不是经过验证的事实。

## 投诉风险规则（day08-v1）

| 条件 | 分数 |
|---|---:|
| VIP 客户 | +60 |
| 客户 complaint_count_30d >= 2 | +30 |
| 强烈不满或要求举报/找主管等 | +30 |
| 运输中达到异常阈值或承运异常（数据库确认） | +20 |
| 明确报告商品安全隐患 | 直接 100，并列为 P0 |

分数封顶 100。P0 是安全隐患报告的专用紧急人工路线（不是单凭总分 100 触发）。

| 优先级 | 条件 | 规则 SLA |
|---|---|---:|
| P0 | 安全隐患报告 | 15 分钟 |
| P1 | 60–100 分（无安全隐患报告） | 30 分钟 |
| P2 | 20–59 分 | 120 分钟 |
| P3 | 0–19 分 | 480 分钟 |

VIP 投诉至少 P1，保持前期项目规则。全部投诉分派至 complaint_specialist；普通投诉不依赖大模型评估。历史投诉次数读取原有客户模拟快照字段，本日不自动维护或重新统计 30 天窗口；物流异常沿用 Day 05 的快照校验。风险分数只是本项目选用的演示业务策略。

## 工作流

客户消息 -> 意图路由 -> 订单归属校验 -> 创建 task -> Worker -> load_customer/load_order -> retrieve_policy -> complaint_risk -> create_ticket -> answer。

- complaint_risk 产生只读评估；写事务内重新读取客户、订单、物流并评估，避免陈旧评估。
- 同 tenant_id + user_id + order_id + category=complaint 的 open/in_progress 工单复用。主动创建投诉工单（POST /tickets）走同一服务。
- 若推荐优先级高于已有工单，在原 ID 上升级；优先级只提升不降低，保留原描述及状态，SLA 截止为 min(原有效截止时间, 当前时间+新 SLA)。旧截止时间无效时按新 SLA 计算。已完成/已关闭不参与复用，允许新投诉。
- 不将其他类型工单强制转换为投诉，不对已有非投诉工单进行升级。
- 工单与 complaint_ticket_created / complaint_ticket_escalated 审计同事务提交。复用不重复写升级审计。旧版本若已存在多个活跃投诉，选优先级最高的一条，不自动合并历史数据。
- 任务返回 complaint_assessment、complaint_action（created/reused/escalated）、ticket 和 answer。退款分支不变。
- 提交投诉仅客户本人订单；客服/管理员可预检本租户订单、可手动升级本租户投诉，但不能冒充客户从聊天发起投诉。

## API

### POST /api/v1/orders/{order_id}/complaint-assessment

请求：{"message":"服务太差，我要投诉"}。此处 POST 用于提供投诉文本，业务只读，不产生任务、工单或审计。返回 order_id、policy_version、score、risk_level、recommended_priority、assigned_group、sla_minutes、reasons、signals。customer 仅本人订单；agent/admin 本租户订单。

### PATCH /api/v1/tickets/{ticket_id}/priority

仅演示 agent/admin 操作本租户未完成投诉工单。请求示例：

```json
{"expected_priority":"P3","priority":"P1","reason":"客服核实后需要加急"}
```

返回 changed、ticket。只允许向更高优先级升级（允许跨级），不能降级、跳过鉴权或重新打开关闭工单。重复合法操作且目标已经达到返回 changed=false；过期预期优先级、普通工单、终态工单返回 409。同租户非授权客户 403，跨租户/不存在 404。升级原因必填，写入审计。SLA 仍按上述不延长规则。

## Windows 使用

先停止旧 API 和 Worker，备份/提交当前代码，将本日 ZIP 解压到 Day 07 根目录并覆盖同名代码。无新依赖、无数据库迁移，不要执行 scripts_seed 或 scripts_demo（会清空已有模拟数据）。

终端 1：

```powershell
Set-Location "C:\Users\20983\Desktop\6\enterprise-customer-service-ticket-agent\backend"
.\.venv\Scripts\Activate.ps1
python -m pytest -q
python -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

终端 2：

```powershell
Set-Location "C:\Users\20983\Desktop\6\enterprise-customer-service-ticket-agent\backend"
.\.venv\Scripts\Activate.ps1
python -m app.worker
```

终端 3：

```powershell
Set-Location "C:\Users\20983\Desktop\6\enterprise-customer-service-ticket-agent\frontend"
npm run build
npm run dev
```

## 功能验收

打开 http://localhost:5173：

1. Agent Lab 选择「普通投诉（无额外风险）」U1002 / O10002，点击投诉风险预检，初始数据预期 P3、0 分。运行请求，创建或复用投诉工单。
2. 同用户订单选择「强投诉（升级原工单）」并运行，预期 P2、30 分、复用原 ID 并缩短 SLA（如果已存在更高优先级工单则不会降级）。
3. 选择 U1005 / O10005 VIP 重复售后强投诉，预期 P1、规则封顶 100；选择安全隐患投诉，预期 P0，原活跃投诉升级。
4. Ticket Center 切换演示角色为客服，打开未完成且非 P0 的投诉工单，选择更高优先级，填写原因并确认。
5. 重复普通投诉不得产生第二个同订单活跃投诉，不得降低原工单优先级。

上述预期基于初始模拟客户数据和工单状态；已操作过的业务数据会影响是否创建、复用、升级。无需重置本地数据库。

## 测试及边界

194 项后端自动化测试通过（165 项历史 + 29 项新增），覆盖意图路由、风险边界、预检无副作用、越权拒绝、LangGraph/fallback、客户主动建单统一升级、并发去重、SLA 不延长、审计失败回滚及终态处理。前端 TypeScript + Vite 构建成功，未进行浏览器交互手动验收。

本日仅演示关键词识别及风险路由，未连接真实投诉渠道、未发送通知或触发真实赔付/退款；安全隐患和 VIP 规则是可配置前的示例策略，阈值不代表行业标准。演示请求头不属于正式认证；原有通用任务查询/SSE 等接口尚未实现全面生产鉴权。SLA 为截止时间计算，不包含实时超时扫描或自动告警。Day 08 也未支持历史投诉计数自动更新或投诉消息完整日志。

## Git

```powershell
Set-Location "C:\Users\20983\Desktop\6\enterprise-customer-service-ticket-agent"
git status
git add README.md docs/day08.md backend/app/api/router.py backend/app/api/schemas.py backend/app/fixtures/mock_data.py backend/app/services/router.py backend/app/services/complaint_service.py backend/app/services/ticket_service.py backend/app/workflow/service_graph.py backend/tests/test_complaint_service.py frontend/src/components/ComplaintAssessment.tsx frontend/src/pages/AgentLab.tsx frontend/src/pages/Tickets.tsx
git diff --cached --stat
git commit -m "day08: classify complaint risks and escalate tickets"
git push origin main
```

## Day 09 预告

SLA 超时检测、工单到期预警与优先处理队列。
