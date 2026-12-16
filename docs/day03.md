# Day 03：工单列表与详情查询

## 今日目标

在 Day 02 客户创建售后工单的基础上，增加工单列表、筛选和详情查询，并确保查询过程执行租户隔离与工单所有权校验。

## 本日实现

- `GET /api/v1/tickets`：查询当前身份可见的工单列表。
- `GET /api/v1/tickets/{ticket_id}`：查询单张工单详情。
- 客户 `customer`：只能查看当前用户自己的工单。
- 客服 `agent`、管理员 `admin`：可以查看当前租户内的工单。
- 所有角色始终按 `tenant_id` 过滤，不能跨租户查询。
- 支持 `status`、`priority` 筛选，以及 `limit`、`offset` 分页参数。
- 前端 Ticket Center 增加客户切换、状态/优先级筛选和详情弹窗。
- 未授权角色返回 403；其他租户或不存在的工单返回 404。

## API 示例

### 1. 查询当前客户的工单

```powershell
Invoke-RestMethod -Method Get `
  -Uri "http://127.0.0.1:8000/api/v1/tickets" `
  -Headers @{
    "x-user-id" = "U1001"
    "x-tenant-id" = "TENANT-DEMO"
    "x-user-role" = "customer"
  }
```

### 2. 按状态和优先级筛选

```powershell
Invoke-RestMethod -Method Get `
  -Uri "http://127.0.0.1:8000/api/v1/tickets?status=open&priority=P1&limit=20&offset=0" `
  -Headers @{
    "x-user-id" = "U1001"
    "x-tenant-id" = "TENANT-DEMO"
    "x-user-role" = "customer"
  }
```

### 3. 查询工单详情

```powershell
Invoke-RestMethod -Method Get `
  -Uri "http://127.0.0.1:8000/api/v1/tickets/TICKET_ID" `
  -Headers @{
    "x-user-id" = "U1001"
    "x-tenant-id" = "TENANT-DEMO"
    "x-user-role" = "customer"
  }
```

将 `TICKET_ID` 替换为实际工单编号。

## 权限规则

| 身份 | 工单列表 | 工单详情 |
|---|---|---|
| customer | 当前租户且当前用户自己的工单 | 只能查看自己的工单 |
| agent | 当前租户全部工单 | 当前租户内工单 |
| admin | 当前租户全部工单 | 当前租户内工单 |
| 其他角色 | 拒绝 | 拒绝 |

当前请求头身份仍然仅用于本地演示。生产环境必须使用可信认证系统生成 `SecurityContext`，不能直接信任客户端传入的用户、租户和角色。

## 测试

在 `backend` 目录执行：

```powershell
python -m pytest -q
```

Day 03 新增 `tests/test_ticket_query.py`，覆盖客户数据隔离、租户隔离、客服角色查询、详情权限、筛选、分页和非法角色。

## Git 提交建议

```powershell
git add backend/app/api/router.py backend/app/services/ticket_query.py backend/tests/test_ticket_query.py frontend/src/pages/Tickets.tsx docs/day03.md README.md
git commit -m "day03: add secure ticket list and detail queries"
git push origin main
```
