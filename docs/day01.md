# Day 01：订单查询最小闭环

## 今日目标

打通一条可验证的客服业务链路：用户问题 → 意图识别 → 提取订单号 → 权限校验 → 查询订单 → 返回结果。

## 本日实现

- `POST /api/v1/chat`：支持自然语言订单查询，例如“帮我查一下订单 O10001 的状态和金额”。
- `GET /api/v1/orders/{order_id}`：提供明确的 RESTful 订单查询接口。
- 订单查询统一经过 `app/services/order_query.py`，复用 `get_order` 的租户隔离和订单所有权检查。
- `ChatRequest` 增加非空和长度校验。
- 订单号提取支持中文与订单号直接相连的写法，例如“查询订单O10001”。

## 验收标准

1. 用户 U1001 可以查询自己的订单 O10001。
2. 用户 U1002 查询 U1001 的订单时返回 HTTP 403。
3. 查询不存在的订单时返回 HTTP 404。
4. 自然语言请求可以识别 `order_query` 并返回订单数据。
5. 空消息、纯空白消息、超长消息不能通过请求校验。
6. 后端测试全部通过。

## 本日暂不实现

- 不调用大模型。
- 不接入 RAG。
- 不执行退款、创建工单或启动 LangGraph 工作流。
- 当前 `x-user-id`、`x-tenant-id`、`x-user-role` 是演示用身份上下文，不是生产级认证；生产环境必须接入可信身份认证，不能信任客户端自行声明的角色。

## 本地测试

在 `backend` 目录执行：

```powershell
python -m pytest -q
```

## Git 提交建议

```powershell
git add backend/app/api/schemas.py backend/app/api/router.py backend/app/services/router.py backend/app/services/order_query.py backend/tests/test_order_query.py docs/day01.md
git commit -m "day01: implement order query MVP"
git push origin main
```
