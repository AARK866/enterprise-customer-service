# Day 07｜模拟退款执行、幂等请求与退款状态管理

## 目标

在 Day 06 退款资格、风险、审批闭环上，完善请求幂等和模拟退款状态生命周期。退款仍是本地 SQLite 模拟业务，不调用真实支付渠道。

### 两层幂等

1. 请求级：POST /api/v1/chat 支持可选 Idempotency-Key（1–128 字符，ASCII 字母数字开头，允许字母数字、点、下划线、冒号及连字符）。
   - 仅退款意图使用 Key；其他意图保留原行为。
   - 同 tenant_id + user_id + Key + 请求内容（经 ChatRequest 去除前后空格的消息、解析订单、角色）复用原 task_id、trace_id，并返回当前 status，idempotent_reuse=true。
   - 首次 keyed 请求返回 idempotent_reuse=false。同作用域同 Key 改变退款请求内容返回 HTTP 409 IDEMPOTENCY_KEY_CONFLICT。
   - 不传 Key 保持原有行为；新的 Key 是新任务，不代表允许再次退款。
   - 映射、任务、task_created 事件在 SQLite BEGIN IMMEDIATE 事务中原子插入；并发重试不会重复建任务、重复生成审批链。
2. 订单级：复用 Day 06 的原子资格校验和 refund_requests.idempotency_key 唯一约束（refund:{tenant_id}:{order_id}）。不同请求 Key 同一订单也不能产生第二笔退款。历史 accepted、processing、succeeded、failed 均阻止第二笔。失败后重新执行、部分退款、退款撤销和超时补偿不在本日范围。

同一 Key 对应失败任务仍返回该任务状态，不自动重新入队；没有 TTL 和清理策略，开发演示时 Key 随任务保留。前端 Key 保存在当前页面实例，修改内容/切换用户/点击“开启新请求”会分配新 Key，刷新页面不保留；API 客户端如需要跨重启重试，应自行保存原 Key。

## 状态机

| 退款状态 | 订单状态 | 支付状态 | 含义 |
|---|---|---|---|
| accepted | refund_processing | paid | 已受理本地模拟退款，尚未完成 |
| processing | refund_processing | paid | 模拟渠道处理中 |
| succeeded | refunded | refunded | 模拟退款成功 |
| failed | refund_failed | paid | 模拟退款失败（暂不自动重试） |

只允许 accepted → processing、processing → succeeded、processing → failed。Day 01–06 的历史 accepted 记录如果关联订单仍为 paid、未发货且金额与归属一致，可从 accepted 进入 processing；否则返回 409，等待人工核实。原数据库不自动修改旧记录。

- 仅演示 agent/admin 可操作本租户状态。
- expected_status 用于比较旧状态；非法跳级、反向流转、并发冲突返回 409。
- 已到达目标状态的合法重复操作返回 changed=false，不重复修改订单或写审计。
- failed 必须提供非空 comment。失败原因记录于 audit_logs.detail_json。
- 退款状态、订单状态、支付状态、refund_status_changed 审计同一事务提交；退款受理本身也写入 refund_mock_submitted 原子审计。
- 状态变更前校验订单金额、支付状态、发货状态和归属，历史多退款行冲突则不执行。任何写入异常均回滚，避免部分更新。
- 总览 refund_total 只统计 succeeded，含义由原来的全部申请金额变为模拟成功金额。

## 接口

- GET /api/v1/refunds?status=accepted：筛选列表；customer 仅本人，agent/admin 本租户。
- GET /api/v1/refunds/{refund_id}：退款详情（相同租户非本人客户为 403，跨租户/不存在为 404）。
- PATCH /api/v1/refunds/{refund_id}/status：演示客服执行模拟状态流转，请求示例：

```json
{"expected_status":"accepted","status":"processing","comment":"开始模拟处理"}
```

后续请求：
```json
{"expected_status":"processing","status":"succeeded","comment":"模拟渠道成功"}
```

失败分支将 status 改为 failed，comment 必须填写失败原因。成功响应含 changed、refund。Swagger 可直接操作演示接口。

## 数据库兼容

只在现有 schema.py 的 CREATE TABLE IF NOT EXISTS 增加 refund_task_keys。联合主键 tenant_id,user_id,idempotency_key；关联 tasks，删除任务时级联删除映射。API 启动时 init_schema 自动创建，原有表与数据不清空，不需要手动迁移/重跑 seed。建议先备份 SQLite 数据库，并关闭旧 API 与 Worker 后更新。此项目 schema 不做外部真实支付状态回填。

## Windows 使用

将本日 ZIP 解压覆盖到 Day 06 项目根目录，保留本地 .env、数据库和虚拟环境。

终端 1（API）：

```powershell
Set-Location "C:\Users\20983\Desktop\6\enterprise-customer-service-ticket-agent\backend"
.\.venv\Scripts\Activate.ps1
python -m pytest -q
python -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

终端 2（Worker）：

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

打开 http://localhost:5173：
1. Agent Lab：使用初始低风险退款 U1002 / O10002。连续两次运行同一消息，观察复用提示及同一 task_id。
2. 进入 Refund Center，查看 accepted 记录；开始处理，再选择模拟成功或失败。
3. 再次刷新列表，确认成功/失败终态；成功金额进入总览。
4. 同一订单新建请求仍由 Day 06 重复退款校验阻止。已修改过模拟订单时，请按当前实际状态验收。初始历史退款 RR-HISTORY-10004 也可用于演示状态流转。

不要为验证而运行 scripts_seed 或 scripts_demo，二者会清空已有演示数据。自动化测试使用临时数据库。

## 测试

165 项自动化测试通过（Day 01–06 原有 139 项，Day 07 新增 26 项），包含并发同 Key、不同 Key 同订单、审批任务复用、跨用户/租户、状态机、失败后拦截、历史数据、订单变化、审计失败回滚、并发竞争和自动建表兼容。LangGraph 与 fallback 旧测试继续通过。前端 TypeScript + Vite build 通过，未进行浏览器手动验收。

## 边界

尚未接入支付网关、回调签名校验、真实支付对账、失败重试及崩溃恢复；本地模拟成功不是实际资金到账。审批角色仍是演示头部身份；通用任务查询/SSE、总览和其他现有演示接口还没有完整生产鉴权。幂等映射保证任务不会重复插入，不保证 Worker 崩溃后的自动恢复。

## Git

```powershell
Set-Location "C:\Users\20983\Desktop\6\enterprise-customer-service-ticket-agent"
git status
git add README.md docs/day07.md backend/app/db/schema.py backend/app/api/router.py backend/app/api/schemas.py backend/app/services/tasking.py backend/app/services/refund_service.py backend/app/services/refund_lifecycle.py backend/tests/test_refund_lifecycle.py frontend/src/pages/AgentLab.tsx frontend/src/pages/Refunds.tsx frontend/src/pages/Dashboard.tsx
git diff --cached --stat
git commit -m "day07: add idempotent refund requests and mock lifecycle"
git push origin main
```

## Day 08 预告

投诉识别、投诉风险分级与工单升级处理。
