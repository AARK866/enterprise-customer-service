# Day 06｜退款资格校验与风险判断

## 本日目标

在 Day 05 的物流与工单能力上，将退款资格（能否进入自动退款链路）与风险（是否需要人工审批）分离，解决原先高金额但不符合资格的订单可能进入自动执行型审批的问题。两个执行引擎统一使用同一套确定性规则。

## 业务规则

规则版本：day06-v1。以下为本项目选用的演示规则，不是实际商家、金融或法律政策。

资格校验顺序：

1. 已有本租户该订单的退款记录（任意状态）：DUPLICATE_REFUND_REQUEST，拒绝重复申请并创建/复用 refund_duplicate 工单。
2. payment_status 不等于 paid：ORDER_NOT_PAID。
3. shipment_status 不等于 not_shipped：RETURN_FLOW_REQUIRED，包括已发货、已签收及物流状态不明确。
4. status 不等于 paid：ORDER_STATUS_NOT_REFUNDABLE。
5. amount 非有限正数：INVALID_REFUND_AMOUNT。
6. 全部通过：PAID_NOT_SHIPPED_FULL_REFUND。

除重复申请外，资格不通过创建/复用 refund_review 工单，不进入能够执行退款的审批链。签收后退货退款涉及商品、时效、验收等信息，当前一律人工核实；没有实现完整七天退货业务。

风险评分（封顶 100）：

| 条件 | 分值 |
|---|---:|
| 金额 >= 5000 元 | +60 |
| VIP 且金额 >= 10000 元 | 额外 +20 |
| recent_refund_count >= 2 | +30 |
| account_age_days < 30 | +30 |
| 金额数据无效 | +60 |
| 退款次数/账户年龄数据无效 | 每项 +30 |
| 已存在退款记录 | 直接 100 |

低风险 0–19，中风险 20–49，高风险 50–100。资格通过才执行风险路由：

- auto_refund：低风险，提交本地模拟退款记录。
- human_approval：中风险，退款专员单级审批；高风险，退款专员 -> 客服主管两级审批。
- manual_review：资格不通过，人工处理工单；不会执行退款。
- duplicate_blocked：已有退款记录，重复退款工单；不会执行退款。

## 接口

GET /api/v1/orders/{order_id}/refund-assessment

响应字段：order_id、amount（无效金额返回 null）、policy_version、eligibility（eligible/reason/message）、risk（score/risk_level/reasons）、decision、approval_chain。

此接口只读，不生成 task、ticket、approval 或 refund。使用 customer 请求头时只能读取本人订单；agent/admin 只能读取本租户订单。非法角色或同租户越权返回 403，跨租户/不存在返回 404。

POST /api/v1/chat

退款意图在创建任务前校验客户身份及订单归属。Worker 调用原 LangGraph 或 fallback；工作流返回 assessment、outcome、refund、ticket 等。退款答案使用固定业务结果模板，不由模型产生资金承诺。

GET /api/v1/refunds

客户只能查询本租户自己的退款；演示 agent/admin 可查询本租户退款。

GET /api/v1/approvals
POST /api/v1/approvals/{approval_id}/decision

要求演示 agent/admin 身份且为本租户。审批必须按顺序，不能覆盖已处理决定；使用请求头用户 ID 记录审批人，而非相信请求体中的审批人名称。拒绝时取消后续审批。实际环境需要可信服务端 RBAC，当前同一演示客服可以处理两个审批角色，未实现审批角色分离和真实身份认证。

## 执行链路

1. 客户 -> 意图路由 -> 校验归属 -> 队列。
2. Worker 原子认领 pending 或 resume_pending 任务。
3. 加载订单、客户、政策参考、历史退款；按同一数据库快照计算资格及风险。
4. LangGraph/fallback 汇聚到共享退款服务。
5. 自动执行时在 BEGIN IMMEDIATE 事务内重新校验，插入唯一退款记录并更新订单为 refund_processing，一起提交。
6. 人工审批时保存绑定订单、金额、策略版本、评估原因、审批链的快照。全部通过后由 Worker 恢复任务，在写事务内重新评估；若资格不通过、金额变化、风险原因新增/分数增加、当前所需审批链扩大或快照缺失，改为人工核实，不执行退款。
7. 旧版本待审批任务没有金额绑定快照，即使完成审批也只转人工核实，不自动退款；旧数据不删除。

本日仅实现业务规则与本地模拟执行，不含真实支付网关、外部幂等回调、崩溃恢复、完整事务性消息投递或失败重试。下一阶段继续完善退款执行的幂等与状态管理。

## 使用方法（Windows PowerShell）

解压补丁到已有 Day 05 项目根目录，覆盖同名代码文件。先备份/提交本地修改；无数据库迁移或新增依赖，不需要重新 seed。注意 scripts_seed 和 scripts_demo 会清空模拟数据，不要用于保留历史数据的项目。

终端 1，API：

```powershell
Set-Location "C:\Users\20983\Desktop\6\enterprise-customer-service-ticket-agent\backend"
.\.venv\Scripts\Activate.ps1
python -m pytest -q
python -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

终端 2，Worker（如果 Day 05 已运行，请停止旧 Worker 后重新启动）：

```powershell
Set-Location "C:\Users\20983\Desktop\6\enterprise-customer-service-ticket-agent\backend"
.\.venv\Scripts\Activate.ps1
python -m app.worker
```

终端 3，前端：

```powershell
Set-Location "C:\Users\20983\Desktop\6\enterprise-customer-service-ticket-agent\frontend"
npm run build
npm run dev
```

打开 http://localhost:5173 的 Agent Lab，选择案例，使用“退款资格预检（只读）”看规则结果，再使用“运行客服请求”提交任务。高风险案例进入 Human Review，按序审批，等待 Worker 执行后返回 Agent Lab 点击“刷新任务结果”。Refund Center 可查看模拟退款记录。

| 初始种子案例 | 预期 |
|---|---|
| U1002 / O10002 / 399 元 | 资格通过，0 分，低风险，提交模拟退款 |
| U1003 / O10003 / 12999 元 | 资格通过，80 分，高风险，两级审批 |
| U1004 / O10004 / 899 元 | 已有退款，100 分，拦截 |
| U1001 / O10001 / 699 元 | 已发货，资格不通过，人工核实 |

如果之前已操作过种子订单，实际结果根据当前数据库而变化，不保证仍是表中初始状态。中风险测试通过自动化测试隔离修改模拟用户数据，不要求修改已有本地数据库。

Swagger： http://127.0.0.1:8000/docs ，使用 GET /api/v1/orders/O10002/refund-assessment，请求头 x-user-id=U1002、x-tenant-id=TENANT-DEMO、x-user-role=customer。

## 验证

在 Day 05 基础上运行 139 项自动化测试（82 项旧测试 + 57 项新增），包括 LangGraph 与 fallback 两条执行路径，风险边界、预检无副作用、角色/租户隔离、高金额不合格拦截、单/双级审批、拒绝、批准后条件变化、并发退款、队列原子认领及投诉回归。测试使用独立临时 SQLite 数据库。前端 tsc + Vite build 成功；未进行真实浏览器手动交互验收。

## Git

```powershell
Set-Location "C:\Users\20983\Desktop\6\enterprise-customer-service-ticket-agent"
git status
git add README.md docs/day06.md backend/app/api/router.py backend/app/api/schemas.py backend/app/services/rules.py backend/app/services/refund_service.py backend/app/services/tools.py backend/app/services/tasking.py backend/app/workflow/service_graph.py backend/tests/test_refund_assessment.py frontend/src/components/RefundAssessment.tsx frontend/src/pages/AgentLab.tsx frontend/src/pages/Approvals.tsx frontend/src/pages/Refunds.tsx
git diff --cached --stat
git commit -m "day06: validate refund eligibility and route risk approvals"
git push origin main
```

## Day 07 预告

模拟退款执行、幂等请求和退款状态管理。
