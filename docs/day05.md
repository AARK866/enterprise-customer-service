# Day 05｜物流查询与物流异常识别

## 目标

复用 Day 01 的订单归属校验和 Day 02–04 的工单创建、去重及状态管理能力，形成物流查询 -> 确定性判断 -> 异常自动建单的最小业务闭环。

## 规则及接口

| 数据条件 | classification | reason_code | 聊天自动建单 |
|---|---|---|---|
| 运输中，0–23 小时未更新 | normal | IN_TRANSIT | 否 |
| 运输中，达到 24 小时未更新 | abnormal | STALE_LOGISTICS | 是 |
| 明确的 exception / delivery_failed / lost | abnormal | CARRIER_EXCEPTION | 是 |
| 已签收 | delivered | DELIVERED | 否 |
| 尚未发货 | not_shipped | NOT_SHIPPED | 否 |
| 缺少物流记录（订单非未发货） | unknown | MISSING_LOGISTICS | 否 |
| 未知的物流状态 | unknown | UNKNOWN_LOGISTICS_STATUS | 否 |
| 运输中更新时间无效或缺失 | unknown | INVALID_UPDATE_HOURS | 否 |

物流表记录优先；若记录不存在，则依据订单未发货状态判定，其他情况保留未知。判断依据是数据库快照而不是用户声称的时长或 LLM 推测。24 小时边界沿用前几天的代码规则（>=24）。

- GET /api/v1/orders/{order_id}/logistics：只读，任何情况下均不建单。返回 order_id、shipment_status、tracking_no、logistics、assessment。
- POST /api/v1/chat：识别物流意图后走 direct_tool。除了上述数据，还返回 intent、mode、answer、ticket、ticket_created。
- customer 仅能访问自己在当前租户的订单；agent/admin 限本租户。跨租户或订单不存在返回 404，同租户越权及非法角色返回 403。
- 物流异常工单 P2、logistics_support、120 分钟 SLA；复用同租户、同客户、同订单、同分类的 open/in_progress 工单。resolved/closed/cancelled 不参与去重。旧工单优先级不自动升级；人工客服查看异常时生成的工单仍归属订单客户。
- 沿用 Day 04 的事务性去重，重复请求区分已新建和已复用。GET 无副作用。

## 文件说明

- backend/app/services/logistics_service.py：物流查询及业务规则。
- backend/app/api/router.py、schemas.py：新增 GET，并统一聊天物流处理逻辑、响应定义。
- backend/app/services/tools.py：新建物流异常工单统一使用 P2。
- backend/app/scripts_demo.py：复用同一业务服务。
- backend/app/fixtures/mock_data.py：增加未发货、已签收两个演示入口，种子知识规则改为“达到 24 小时”以与实现一致。
- backend/tests/test_logistics_service.py：回归、边界、权限、并发及 Mock case 集成测试。
- frontend/src/components/LogisticsResult.tsx、frontend/src/pages/AgentLab.tsx：结构化显示查询结果、物流节点、异常原因、工单处理结果。

## Windows 使用方法

将 Day 05 ZIP 解压到项目根目录（有 backend/、frontend/ 和 README.md 的目录），覆盖同名代码文件。先确认 Day 04 已完成，并提交或备份本地修改。

后端 PowerShell：

```powershell
Set-Location "C:\Users\20983\Desktop\6\enterprise-customer-service-ticket-agent\backend"
.\.venv\Scripts\Activate.ps1
python -m pytest -q
python -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

若依赖已安装，不必再次安装。不要执行 app.scripts_seed 或 app.scripts_demo 来验证已有数据：两者都会重置模拟数据。

另开 PowerShell：

```powershell
Set-Location "C:\Users\20983\Desktop\6\enterprise-customer-service-ticket-agent\frontend"
npm run build
npm run dev
```

如尚未安装前端依赖，先 npm install。打开 http://localhost:5173 进入 Agent Lab。

## 验收

Swagger：http://127.0.0.1:8000/docs

1. GET /api/v1/orders/O10001/logistics，演示身份 U1001 / TENANT-DEMO / customer。原始种子为运输中 38 小时未更新，返回 STALE_LOGISTICS；不建单。
2. Agent Lab 选择“物流38小时未更新”，运行：如果没有未完成物流工单则新建 P2，否则显示复用。
3. 再次运行相同问题，返回同一工单 ID，ticket_created=false。进入 Ticket Center 查看。
4. 选择 U1002 的“物流查询：尚未发货”及 U1005 的“物流查询：已签收”，均不建单。
5. 将 U1001 订单改用 U1002 身份请求，预期 403；跨租户预期 404。
6. pytest 在临时数据库运行，覆盖不可见订单、未知数据、24 小时边界、并发建单等行为。

## 边界

当前依然使用 SQLite + Mock 快照，不接入实时承运商 API；last_update_hours 是种子快照字段而非实时计时。没有新增依赖或数据库迁移，不会更新已有数据库的知识条目；此前知识条目如仍写“超过 24 小时”，本日代码边界为 >=24，新种子已统一。头部身份仅是本地演示机制，并非生产认证。旧活跃工单不自动改优先级，也不实现主动轮询或告警推送。

## Git

```powershell
Set-Location "C:\Users\20983\Desktop\6\enterprise-customer-service-ticket-agent"
git status
git add README.md docs/day05.md backend/app/api/router.py backend/app/api/schemas.py backend/app/services/logistics_service.py backend/app/services/tools.py backend/app/scripts_demo.py backend/app/fixtures/mock_data.py backend/tests/test_logistics_service.py frontend/src/components/LogisticsResult.tsx frontend/src/pages/AgentLab.tsx
git diff --cached --stat
git commit -m "day05: implement logistics lookup and anomaly handling"
git push origin main
```

仅提交本日代码与文档，不提交本地配置、虚拟环境、真实数据或构建产物。

## Day 06 预告

退款资格规则和退款风险判断。
