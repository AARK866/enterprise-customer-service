# Day 04：工单状态机与生命周期管理

## 本日目标

基于 Day 01–03 的订单查询、工单创建和工单查询功能，实现客服受理、处理、解决、关闭工单的最小闭环。

## 状态机

| 当前状态 | 唯一允许的目标状态 |
| --- | --- |
| open（待受理） | in_progress（处理中） |
| in_progress | resolved（已解决） |
| resolved | closed（已关闭） |
| closed | 无 |
| cancelled（兼容历史数据） | 无 |

暂不支持撤销、重新打开、转派和自定义状态。
已有 resolved 工单可以直接关闭，已有 cancelled 工单仍可查询。

## API

`PATCH /api/v1/tickets/{ticket_id}/status`

请求体示例：

```json
{"expected_status":"open","status":"in_progress"}
```

- expected_status: 客服加载工单时读到的状态。
- status: 目标状态。
- agent/admin 可以操作当前租户内工单。customer 仅能查询。
- HTTP 200：变更成功，changed=true；如果同一个合法流转已执行，changed=false。
- HTTP 403：角色不允许修改。
- HTTP 404：不存在或不属于当前租户。
- HTTP 409：非法状态流转或旧状态与当前状态冲突。
- HTTP 422：请求体状态不在允许的枚举值中。

## 一次完整 API 验证（PowerShell）

先启动后端，使用 Day 02 创建的待受理工单；也可以通过 Ticket Center 创建新的工单。
不需要重新 seed，避免清空已有数据。

```powershell
$headers = @{
    "x-user-id" = "agent-demo"
    "x-user-role" = "agent"
    "x-tenant-id" = "TENANT-DEMO"
}

$tickets = Invoke-RestMethod -Uri "http://127.0.0.1:8000/api/v1/tickets?status=open" -Headers $headers
$tickets | Format-Table id,user_id,status
# 手动确认要操作的演示工单，替换成真实 ID
$ticketId = "替换为工单编号"
$uri = "http://127.0.0.1:8000/api/v1/tickets/$ticketId/status"

# 受理
Invoke-RestMethod -Method Patch -Uri $uri -Headers $headers -ContentType "application/json" -Body '{"expected_status":"open","status":"in_progress"}'
# 解决
Invoke-RestMethod -Method Patch -Uri $uri -Headers $headers -ContentType "application/json" -Body '{"expected_status":"in_progress","status":"resolved"}'
# 关闭
Invoke-RestMethod -Method Patch -Uri $uri -Headers $headers -ContentType "application/json" -Body '{"expected_status":"resolved","status":"closed"}'
```

## 工程设计

- API 接收并校验请求，Service 层执行状态机与权限规则，SQLite 持久化。
- 使用 BEGIN IMMEDIATE 将读取、状态校验、条件 UPDATE 和 audit_logs INSERT 放到同一个写事务中。数据库异常时回滚，防止状态更新却没有审计记录。
- 审计记录 action=ticket_status_changed，记录 actor_id、trace_id、tenant_id、ticket_id、from_status、to_status 和 actor_role。
- 重复执行已经成功的同一合法流转不重复写审计。不是任意请求的通用幂等键；过期请求可能返回 409。
- 创建工单的去重范围扩展为 open/in_progress，并放到单个写事务；resolved/closed 不阻止新工单。Dashboard 的 open_tickets 统计两种未解决状态。
- 前端切换客户/客服角色，客服在工单详情点击下一步状态按钮。收到 409 时重新加载详情。
- 不改表结构，不新增依赖，不覆盖 .env、数据库、虚拟环境。

## 测试与局限

```powershell
cd backend
.\.venv\Scripts\Activate.ps1
python -m pytest -q
```

Day04 新增 19 个测试用例（含参数化），累计 50 个。
测试使用临时 SQLite 数据库；覆盖合法流转、禁止跳转、角色权限、跨租户、历史状态、重复请求、并发、审计失败回滚和活动工单去重。
前端：修复原有 AgentLab 的 React 19 useRef 类型、Approvals 的异步 effect 返回值、tsconfig.node.json 编译选项问题。TypeScript 与 Vite 构建已通过（仍有大包体积优化提示），请在本机再次运行 npm run build 验证。未进行浏览器自动化验证。

请求头身份仍是本地演示，不是可信认证；其他原有 API 的权限控制不在本日重构范围内。当前 SQLite 并发策略适合演示项目，生产级权限、超时/重试和数据库扩展后续再做。

## Git 提交

在项目根目录执行：

```powershell
git add README.md docs/day04.md backend/app/api/router.py backend/app/api/schemas.py backend/app/services/tools.py backend/app/services/ticket_status.py backend/tests/test_ticket_status.py frontend/src/pages/Tickets.tsx frontend/src/pages/AgentLab.tsx frontend/src/pages/Approvals.tsx frontend/tsconfig.node.json
git commit -m "day04: implement ticket lifecycle and audit"
git push origin main
```
