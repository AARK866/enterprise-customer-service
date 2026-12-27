# Day 11：RAG 知识库管理与文档入库

## 功能

基于 Day 10 的客服业务和审批流程，完善知识库从导入、版本、发布到实际检索的闭环。所有新增文档仍保存在本地 SQLite，不增加依赖。

- 管理员在 Knowledge Center 粘贴文本或选择 UTF-8 TXT / Markdown（前端读取后以 JSON 正文入库）。不上传原始文件、不解析 PDF/DOCX 或 PDF 扫描件。文本上限 20,000 字符，文件选择上限 100,000 字节。
- 每条版本包含文档标识 document_key、版本、分类、产品范围、标题、UTC 生效日期、正文、关键词、可选来源文件名和正文 SHA-256。哈希基于经过校验和去除首尾空白后保存的正文，不等于原始文件二进制哈希。
- 同一租户的同一文档版本唯一；同一 document_key 的分类和产品范围保持一致。各版本内容不可原地编辑、删除；如需更正，创建新版本。
- 草稿 draft -> 已发布 active -> 已停用 inactive，也可直接停用草稿。已停用版本保留历史，不能重新激活。若需要使用旧内容，创建新的版本。
- 只允许当前已经生效的草稿发布；未来日期的文档需等到生效日，再手动发布（没有自动定时发布）。新版本发布时同一事务停用同文档的其他 active 版本；禁止用更早生效日期覆盖当前已生效版本。同一天的不同版本若并发发布，按串行提交的后一次生效。
- 新建、发布、停用均写入 audit_logs，发布及旧版本停用与审计同一 SQLite 事务。重复版本或状态冲突返回 409。
- 客户、审批角色只能查询已发布且有效的文档；客服和管理员可以查看当前租户版本历史，只有管理员能创建及发布/停用。检索始终过滤当前租户、已发布、生效日期及可选分类、产品（产品过滤同时允许 all）。
- 旧版中文检索以整段中文字符串当一个 token，容易错过关键词。Day 11 增加中文字二元切分（相邻两个汉字为一个 term）和零分候选排除，保留原轻量词项分数、Jaccard 相似度和 RRF 流程。并非真正 BM25 或向量 Embedding；字段名 bm25_score/vector_score 为兼容原项目。
- FAQ 没有有效命中时返回“当前知识库没有足够依据。”；引用仅指向实际返回的正文，包含 id、document_key、title、version 和 effective_from。工作流检索同样使用当前任务租户。Trace Explorer 改为本租户客服/管理员可查，无法归属到任务的历史 Trace 不再返回。
- 知识文档仅作为解释依据，不改变退款、风控、审批或工单确定性业务规则。非 Mock 模式提示 LLM 不遵循文档中的指令，但还不构成完整提示注入防护。

## API

| 方法 | 路径 | 功能 |
| --- | --- | --- |
| GET | /api/v1/knowledge?status=draft&limit=30&offset=0 | 版本列表，支持状态、分类、文档标识及分页 |
| POST | /api/v1/knowledge | JSON 创建草稿 |
| PATCH | /api/v1/knowledge/{knowledge_id}/status | 发布 / 停用（expected_status, status, reason） |
| GET | /api/v1/knowledge/search?q=电子发票怎么开&top_n=5 | 只读检索预览（可选 category / product_type） |

POST 示例：
```json
{
  "document_key": "demo-invoice-policy",
  "category": "invoice",
  "product_type": "all",
  "title": "演示电子发票说明",
  "version": "v1",
  "effective_from": "2026-01-01",
  "content": "演示发票申请需在订单详情选择发票类型并填写信息。",
  "keywords": ["电子发票", "演示发票"]
}
```

PATCH 示例：`{"expected_status":"draft","status":"active","reason":"已核对演示政策"}`。
管理员演示请求头：x-user-id=knowledge-admin-demo、x-user-role=admin、x-tenant-id=TENANT-DEMO。

## 数据迁移

API 或 Worker 启动会在旧 knowledge 表新增 tenant_id、document_key、source_name、content_sha256，自动补齐旧记录信息并创建索引。不清除订单、工单、审批或已有知识。之前的知识库是无租户字段的单一演示空间，默认归入 TENANT-DEMO；已知内置退款 V2/V3 使用相同文档标识，未知旧文档按旧 ID 生成独立稳定标识，不猜测版本归属。该归属假设只适用于本演示项目。如果以前已自行把多个租户知识混存，请先备份并手工整理归属，勿直接用于实际业务。

## 运行体验

在 backend 目录（激活原虚拟环境）：

```powershell
python -m pytest -q
python -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

另一个终端在 frontend 目录：

```powershell
npm run dev
```

打开 http://localhost:5173 ，进入 Knowledge Center：
1. 选择知识库管理员，点击导入知识，粘贴一段纯文本或选择 UTF-8 TXT/MD 文件。
2. 填写文档标识、版本、分类和生效日期，在正文加入一个仅该文档包含的测试关键词（例如 zqxvunique）。
3. 保存草稿，使用检索预览输入测试关键词，确认尚未命中。
4. 填写发布原因并发布，重新检索，确认出现相应版本。
5. 点击该记录的新版本，使用相同文档标识、不同版本号，修改正文后发布，观察旧版本自动停用。
6. 切换客户角色确认只能看到有效知识。Agent Lab 的发票 FAQ 可以直接验证真实使用这条检索链路（若使用演示专用关键词，请在检索预览测试）。

无需重新运行 scripts_seed（该命令会清空演示数据）。工作流相关任务仍需要原 Worker 进程。

## 实现边界

不支持 PDF/DOCX 解析、文档切片、真实 Embedding、向量数据库或定时发布；后续迭代补充。当前认证仍是演示 HTTP 请求头，文档不应包含真实隐私或业务机密。其他尚未治理的历史运营接口（如 bad case、dashboard）不属于本日范围。

## Git

```powershell
git add README.md docs/day11.md backend/app/db/schema.py backend/app/scripts_seed.py backend/app/api/knowledge.py backend/app/api/router.py backend/app/services/knowledge_service.py backend/app/rag/hybrid.py backend/app/workflow/service_graph.py backend/tests/test_knowledge_service.py frontend/src/pages/Knowledge.tsx frontend/src/pages/Traces.tsx
git diff --cached --stat
git commit -m "day11: add versioned tenant knowledge ingestion and publishing"
git push origin main
```
