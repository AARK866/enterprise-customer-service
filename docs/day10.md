# Day 10：人工审批权限与任务流转

## 目标

在 Day 06 的退款资格及风控、Day 07 的模拟退款幂等基础上，补齐人工审批角色分离、审批意见、审批审计和任务进度访问控制。Day 09 的 SLA 功能保持不变。

## 审批权限和流程

| 演示角色 | 查看审批 | 决策权限 |
| --- | --- | --- |
| customer | 否 | 无 |
| agent / admin | 本租户 | 只读，不可代签 |
| refund_specialist | 本租户 | 退款专员步骤 |
| service_manager | 本租户 | 客服主管步骤 |

- 中风险：退款专员审批；高风险：退款专员 -> 客服主管两级审批。
- 必须按顺序；禁止申请人自批；两级审批必须使用不同的审批人 ID。
- 审批意见必填（1–500 字符）；身份从当前演示请求头取，不以 body 中的 approver_user_id 为准。如仍传这个兼容字段，与请求头不一致时拒绝。
- 任一级拒绝，后续 pending 审批变为 cancelled，任务进入 resume_pending，Worker 结束流程且不退款。
- 全部通过后任务进入 resume_pending；Worker 必须重新核验审批角色凭证、人员分离、序号、订单、原审批金额、资格和风险，再决定是否提交模拟退款。旧版审批缺少角色凭证时，转人工工单而非直接退款。
- 同一审批重复或并发请求返回 409，审批只生效一次。审批记录、取消后续审批、任务状态、审批事件和审计日志同一数据库事务提交。
- 工单状态、退款状态机及 SLA 扫描均沿用已有实现。
- 旧数据库增加 nullable decided_by_role 列及两个索引，由 API 或 Worker 启动执行向后兼容的迁移；不删除旧记录。尚未决策的旧审批仍可由正确角色处理，已批准但缺失角色凭证的旧链不会自动执行退款。

## API

| 方法 | 路径 | 变更 |
| --- | --- | --- |
| GET | /api/v1/approvals?status=pending&actionable=true | 状态过滤、只看可审批项（默认仍返回本租户所有审批） |
| POST | /api/v1/approvals/{approval_id}/decision | 角色检查、顺序检查、意见、审计及事务 |
| GET | /api/v1/tasks/{task_id} | 校验任务所属租户、客户订单任务的所有者 |
| GET | /api/v1/tasks/{task_id}/event-log?after=0&limit=100 | 授权事件增量查询 |
| GET | /api/v1/tasks/{task_id}/events | 原 SSE 接口保留，增加同样的权限校验 |

客服和管理员可查本租户任务，退款专员与客服主管只能查本租户退款任务，客户只查自己的任务。跨租户或不存在的任务返回 404；同租户越权返回 403。事件列表用最后一个事件 ID 作为 after 游标（limit 最大 200）。Agent Lab 改为携带身份请求头的增量轮询，以便审批过程中也能继续跟踪任务，不将演示身份写进 URL。审批意见与审批人 ID 只保留在员工审批列表及审计记录中，不进入新增的客户审批事件。

## 本地体验

在 backend 目录激活原虚拟环境：

```powershell
python -m pytest -q
python -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

另一个后端终端运行 Worker：

```powershell
python -m app.worker
```

在 frontend 目录运行 `npm run dev`，打开 http://localhost:5173 ：

1. Agent Lab 选择高风险退款案例（U1003，O10003），提交。当前订单必须仍符合自动退款基本资格；如果之前已经退款或状态变化，请不要重置真实数据或强制改订单。
2. Human Review 选择退款专员，填写意见并通过第一级。
3. 切换客服主管，通过第二级。未完成第一级时第二级不可操作。
4. 查看 Agent Lab 的任务进度，或刷新页面中的任务结果；全部通过后 Worker 恢复，符合条件才在 Refund Center 生成 accepted 模拟退款记录。
5. 对另一条有效待审批申请尝试拒绝，验证不会创建退款记录。

Swagger /docs 可用以下演示头测试：

- x-tenant-id: TENANT-DEMO
- x-user-id: refund-specialist-demo；x-user-role: refund_specialist
- x-user-id: service-manager-demo；x-user-role: service_manager

POST body 示例：`{"status":"approved","comment":"已核对订单、退款资格及风险"}`。

## 实现边界

身份仍是自声明的演示 HTTP 请求头，并非真实登录、角色授权或生产安全边界。Day 10 不引入支付 SDK、不执行真实退款。Worker 不包含崩溃后 running 任务自动恢复机制；跨退款写入与任务最终结果的全过程也不是单一事务。未改造其他历史运营接口（例如 Trace Explorer）的全局可见性，后续需要统一安全治理。

## Git 提交

```powershell
git add README.md docs/day10.md backend/app/api/router.py backend/app/api/schemas.py backend/app/db/schema.py backend/app/services/approval_service.py backend/app/services/tasking.py backend/app/worker.py backend/app/workflow/service_graph.py backend/tests/test_approval_service.py backend/tests/test_refund_assessment.py frontend/src/pages/Approvals.tsx frontend/src/pages/AgentLab.tsx
git diff --cached --stat
git commit -m "day10: enforce reviewer roles and resume approved tasks"
git push origin main
```
