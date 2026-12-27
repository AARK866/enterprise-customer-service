# Day 09：SLA 超时检测、工单预警与优先处理队列

## 今日目标

在 Day 08 的投诉升级规则基础上，持续监测未完成工单的 SLA，不改变已有风险评分、工单状态机或退款流程。

## 规则

- 仅检查 `open` / `in_progress` 工单。
- 剩余时间大于 10 分钟：normal；大于 0 且不超过 10 分钟：warning；到期或超时：overdue。
- 空值或无法解析的时间标记 invalid_deadline，需要人工核实；不凭空生成超时告警。
- 队列依次按是否超时、P0→P3、截止时间、工单 ID 排序。同等级工单中有效截止时间先于无效截止时间。
- 只提升处理队列中的顺序，不自动修改工单优先级或延长 SLA。
- 历史 SLA 字符串没有时区时沿用其服务器本地时间语义；带时区的日期转换为 UTC 后比较。迁移环境时应保持服务器时区一致。
- 预警唯一键：租户 + 工单 + UTC 截止时间 + 预警级别。相同截止时间可以先 warning 再 overdue；变更后的新截止时间独立记录。
- 告警和 audit_logs 在同一个 SQLite 写事务中提交；已解决工单退出队列，但历史预警仍保留。
- Worker 启动立即扫描，然后在任务运行间隙约每 60 秒跨租户扫描；长任务可能推迟扫描，并非硬实时调度。
- 现阶段仅生成站内预警和队列，不发送邮件、短信或真实外部通知。

## API

以下均仅允许演示客服 agent 或 admin，并严格使用其当前 tenant_id。GET 请求只读；唯一跨租户扫描入口是内部 Worker。

| Method | Path | 功能 |
| --- | --- | --- |
| GET | /api/v1/sla/overview | 实时 SLA 分类数量 |
| GET | /api/v1/sla/alerts?alert_type=overdue&limit=20&offset=0 | 历史预警，可筛选 |
| POST | /api/v1/sla/scan | 立即扫描本租户并保存新预警 |
| GET | /api/v1/tickets/priority-queue?state=warning&limit=20&offset=0 | 优先队列，可筛选分页 |

GET 列表支持 limit 1–100 和 offset >= 0。未授权角色返回 403，非法参数返回 422。新静态路由在 /tickets/{ticket_id} 之前注册。

## 数据库更新

启动 API 或 Worker 自动创建 sla_alerts 和两个索引，所有操作为 CREATE IF NOT EXISTS。不执行 seed、不删除已有数据库状态。演示身份仍只是客户端请求头，不是生产认证。

## 本地测试和体验

在 backend 目录，已激活虚拟环境后：

```powershell
python -m pytest -q
python -m app.scripts_sla_demo
python -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

演示脚本可选，只允许 MOCK_MODE=true，并要求已存在 TENANT-DEMO 的 U1001。它只插入固定 ID 的 3 张演示工单（已超时 5 分钟、剩余 5 分钟、剩余 60 分钟），重复运行不会重置它们，也不修改任何已有工单。真实时间流逝时分类会变化。

另开终端在 backend 目录激活虚拟环境并运行：

```powershell
python -m app.worker
```

前端终端在 frontend 目录运行：

```powershell
npm run build
npm run dev
```

打开 http://localhost:5173 ，点击 SLA Center。立即扫描并重复扫描，检查相同截止时间和级别不会重复记录；再到 Ticket Center 用客服角色受理并解决一张演示工单，刷新 SLA Center，确认其退出队列而历史预警仍存在。

PowerShell API 示例：

```powershell
$headers = @{
  "x-user-id" = "agent-demo"
  "x-user-role" = "agent"
  "x-tenant-id" = "TENANT-DEMO"
}
Invoke-RestMethod -Uri "http://127.0.0.1:8000/api/v1/sla/overview" -Headers $headers
Invoke-RestMethod -Uri "http://127.0.0.1:8000/api/v1/sla/scan" -Method Post -Headers $headers
Invoke-RestMethod -Uri "http://127.0.0.1:8000/api/v1/tickets/priority-queue" -Headers $headers
```

## 提交建议

只暂存本次代码和文档，避免提交本地数据库和依赖：

```powershell
git add .gitignore README.md docs/day09.md backend/app/api/router.py backend/app/api/sla.py backend/app/db/schema.py backend/app/services/sla_service.py backend/app/scripts_sla_demo.py backend/app/worker.py backend/tests/test_sla_service.py frontend/src/App.tsx frontend/src/pages/SLA.tsx
git diff --cached --stat
git commit -m "day09: add SLA monitoring and priority queue"
git push origin main
```
