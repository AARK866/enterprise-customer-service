# Day 12：RAG 文档切片与 Chunk 管理

## 今日目标

保持 Day 11 的原文、不可变版本和权限规则，将检索从整篇文档改为片段级检索，为下一阶段 BM25 / 混合检索做准备。

## 实现

- `app/rag/chunking.py`：每个窗口最多 500 个 Unicode 码点，重叠 80 个码点；窗口后半段优先选择最后一个换行或中英文句末标点，否则硬切。较短文档只产生一个切片，空白文档不产生切片。保留精确正文子串，不额外去空格；偏移以**已入库正文**为准（Day 11 入库时去除首尾空白），0 起始、右端不包含。前端 JS 如需根据偏移高亮原文，应按 Unicode 码点转换，不能直接按 UTF-16 下标切。
- 新表 `knowledge_chunks`：id（文档版本 ID + 固定序号）、knowledge_id（外键）、chunk_index、start_offset、end_offset、content、content_sha256、algorithm_version。原文仍在 knowledge，不会被切片覆盖。同一版本、同一算法的重建生成稳定 ID。
- 导入草稿、切片生成和审计在同一事务完成；发布前校验完整切片集合，若损坏返回 409 KNOWLEDGE_CHUNKS_NOT_READY。管理员可从原文重建并记录审计原因；完全一致时返回 changed=false，不产生重复审计。不提供直接编辑切片的 API，修改正文须新建文档版本。
- 启动时自动建表并为没有切片的旧文档回填；原有正文、版本、状态和租户不变。不全的切片集合需管理员重建。旧空白正文保留但不可检索。
- 检索通过关联父文档过滤租户、状态、生效日期、分类与产品范围。以正文词项重合为候选条件，不再仅凭标题/关键词匹配返回内容；仍使用原轻量 lexical/Jaccard/RRF 分数，排序单位是切片。top_n 表示切片数量，同一文档多个片段可以分别出现。
- FAQ 仅返回最佳切片及其引用（无有效匹配继续提示依据不足）。检索结果的 id 仍是原文档版本 ID，新增 chunk_id、chunk_index、start_offset、end_offset、chunk_sha256、algorithm_version。content 改为命中片段；content_sha256 仍是完整原文的哈希，chunk_sha256 是当前片段哈希。
- 前端 Knowledge Center 的切片预览显示正文、偏移、哈希、算法版本和序号。列表显示 chunk_count；检索卡片使用 chunk_id 作为唯一键。管理员可填写原因直接执行重建；客服可查历史切片，客户和审批角色仅能查看已发布且实际生效的本租户切片。

## API

已有列表/导入/发布响应的文档对象新增 chunk_count，检索与 FAQ 引用增加切片信息。

| 方法 | 路径 | 功能 |
| --- | --- | --- |
| GET | /api/v1/knowledge/{knowledge_id}/chunks | 查看文档版本的全部切片（根据角色、租户、状态访问） |
| POST | /api/v1/knowledge/{knowledge_id}/reindex | 管理员重建切片，JSON body: {"reason":"核对切片"} |
| GET | /api/v1/knowledge/search?q=发票&top_n=5 | 检索前五个命中切片，可选分类和产品范围 |

GET 切片返回 knowledge_id、version、chunk_count、items。重建返回 knowledge_id、changed、chunk_count。跨租户与不可见文档为 404，无角色权限为 403，空白重建原因 422。

## 本地启动与体验

先停止 API、Worker，建议备份原 SQLite 文件。将 Day 12 ZIP 内部文件直接覆盖**项目根目录**。需要已经应用 Day 11；不新增 requirements 或 npm 依赖，不要重新运行 seed（会重置数据）。

PowerShell 第一个终端（backend 目录）：

```powershell
.\.venv\Scripts\Activate.ps1
python -m pytest -q
python -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

第二个终端（frontend 目录）：

```powershell
npm run dev
```

打开 http://localhost:5173 的 Knowledge Center：

1. 管理员导入包含 1000 字以上的文本，在后半部分加入唯一测试词（例如 day12unique）。保存草稿。
2. 点击“查看（切片数量）”，查看各个切片的文字和范围；展开可见 SHA-256 与 Chunk ID。
3. 草稿不能检索。发布后搜索 day12unique，观察只返回实际包含该词的片段。
4. 管理员输入重建原因并点击“重建切片”，正常索引返回无需重复重建。
5. 导入新版本并发布，确认旧版切片仍可由客服查看，但不会出现在检索中；客户不能访问旧版。
6. Agent Lab 的电子发票 FAQ 仍可调用已有知识并返回精确的片段引用。退款/投诉工作流需另启原 Worker：`python -m app.worker`。

## 当前边界

500/80 为本阶段固定字符窗口，不是模型 token 数；分割优先断句，但不能保证长词或 Markdown 结构完整，不对重叠片段做去重，无真正 BM25、向量 Embedding 或向量数据库，FAQ 不跨多个切片综合生成。SQLite 与现有演示 HTTP 身份头不适用于生产数据。启动回填只处理无切片记录，手工损坏或局部缺失需通过重建接口修复。

## Git

```powershell
git add README.md docs/day12.md backend/app/db/schema.py backend/app/scripts_seed.py backend/app/rag/chunking.py backend/app/rag/hybrid.py backend/app/services/knowledge_service.py backend/app/api/knowledge.py backend/app/api/router.py backend/app/workflow/service_graph.py backend/tests/test_knowledge_service.py backend/tests/test_knowledge_chunks.py frontend/src/pages/Knowledge.tsx
git diff --cached --stat
git commit -m "day12: add knowledge chunk indexing and passage retrieval"
git push origin main
```
