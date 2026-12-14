# Day 02：客户主动创建售后工单

## 今日目标

在 Day 01 订单查询能力上，增加客户主动创建售后工单的 API 与 Ticket Center 操作入口。

## 本日实现

- `POST /api/v1/tickets`：客户主动创建售后工单。
- 支持关联订单，也支持创建不关联订单的通用工单。
- 使用 `SecurityContext` 识别演示客户；关联订单时校验租户与订单所有权。
- Pydantic 校验订单号、工单分类、问题描述长度和空白内容。
- 复用原有工单服务，自动计算优先级、分配处理组、生成 SLA 截止时间。
- 同一客户、同一订单、同一分类存在未完成工单时复用原工单，避免重复创建。
- VIP 投诉沿用原规则自动升级为 P1。
- Ticket Center 增加创建工单弹窗。

## API 示例

```powershell
Invoke-RestMethod -Method Post `
  -Uri "http://127.0.0.1:8000/api/v1/tickets" `
  -Headers @{
    "x-user-id" = "U1001"
    "x-tenant-id" = "TENANT-DEMO"
    "x-user-role" = "customer"
  } `
  -ContentType "application/json" `
  -Body '{"order_id":"O10001","category":"after_sales","description":"商品无法正常使用，请协助处理。"}'
```

首次创建返回 HTTP 201，重复请求复用已有未完成工单并返回 HTTP 200。

## 本地测试

在 `backend` 目录执行：

```powershell
python -m pytest -q
```

## 演示身份说明

请求头身份仍然只是本地演示机制，不是生产认证。生产环境必须从可信认证上下文获取用户、租户和角色。

## Git 提交建议

```powershell
git add backend/app/api/router.py backend/app/api/schemas.py backend/app/services/tools.py backend/app/services/ticket_service.py backend/tests/test_ticket_creation.py frontend/src/pages/Tickets.tsx docs/day02.md README.md
git commit -m "day02: add customer ticket creation"
git push origin main
```
