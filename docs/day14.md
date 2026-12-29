# Day 14：Embedding 与语义向量检索

## 今日实现

在 Day 13 的真实 BM25、稀疏 TF-IDF 和 RRF 词项检索基础上新增第三类检索能力：归一化向量的余弦相似度。真实模型通过 OpenAI-compatible Embeddings HTTP 接口接入；不强制依赖外部服务。

- 默认 `mock`：32 维固定概念向量，按少量中文客服概念及常见同义表述设置独立坐标，归一化后比较。没有训练模型能力，也不会把未识别概念随机散列成碰撞；未知概念返回零向量。适合流程演示，不等价于真实语义 Embedding。
- `openai_compatible`：使用现有 httpx，POST 到自定义 API 基础地址的 /embeddings，发送 model、input（最多 16 个文本一批），按响应 data[].index 对齐结果，验证数量、索引、维度、数值和非零范数。模型输出按 L2 归一化，模型或网络不可用返回安全错误，不记录响应正文、Key 或查询到向量缓存中。未主动调用任何真实第三方模型进行验证；已使用 HTTP 模拟响应测试适配器。
- `disabled`：关闭向量构建和查询；Day 13 词项检索仍可用。

## 模型配置

默认无需修改已有 .env。可在项目根目录的 .env（**不是** .env.example）添加或修改以下设置：

```dotenv
EMBEDDING_PROVIDER=mock
EMBEDDING_MODEL=mock-concepts-v1
EMBEDDING_DIMENSIONS=32
EMBEDDING_TIMEOUT_SECONDS=20
EMBEDDING_MIN_SIMILARITY=0.55
RAG_DEFAULT_MODE=hybrid
```

真实模型（以下为配置模板，按自己的服务填写，不是可直接访问的服务）：

```dotenv
EMBEDDING_PROVIDER=openai_compatible
EMBEDDING_BASE_URL=https://your-embedding-service.example/v1
EMBEDDING_API_KEY=your-own-key
EMBEDDING_MODEL=your-embedding-model
EMBEDDING_DIMENSIONS=768
EMBEDDING_TIMEOUT_SECONDS=20
EMBEDDING_MIN_SIMILARITY=0.55
RAG_DEFAULT_MODE=semantic_hybrid
```

指定 API 的基础地址而不是含 /embeddings 的完整 URL。EMBEDDING_DIMENSIONS 必须等于所用模型的实际输出维度（1–4096）；这里 768 是示例，不是所有模型的默认维度。适配器不强制传 dimensions 参数。远端必须 HTTPS 且需要 Key；本机回环地址 localhost、127.0.0.1、::1 允许 HTTP 和空 Key（例如有兼容 API 的本地模型服务器）。不会跟随重定向或读取系统 HTTP 代理设置。请勿把 Key 写入 Git。修改配置后重启 API 和 Worker、在知识库重新构建当前模型的向量。

RAG_DEFAULT_MODE 默认 hybrid（保持 Day 13 现有行为）。若明确设置 semantic_hybrid，聊天 FAQ 和业务 Agent 的知识检索即按新模式运行。若使用远程模型，此配置意味着相关查询文本可能发送给所配置的服务，务必确认授权和数据合规；真实生产客服身份认证、限流、隐私过滤尚未实现。

## 缓存与权限

新增 knowledge_embeddings 表：
- 复合主键 (chunk_id, profile_key)，chunk_id 外键关联 knowledge_chunks，切片删除时自动级联删除。
- profile_key 是 provider、model、endpoint、dimensions 和适配器版本的哈希；修改模型、端点、维度后旧向量不再作为当前索引使用。阈值、超时和 API Key 轮换不改变模型索引身份。
- 保存 chunk_sha256、dimensions、vector_json、updated_at，不保存查询向量或 API Key。读取时重新检查正文哈希、维度及数值；损坏记录视为缺失。
- 管理员构建时先验证完整切片集合，随后在 SQLite 事务外请求模型，所有向量成功且正文未发生变化后，在一个事务中写入缓存与审计。正常构建只处理缺失/无效向量；重复操作无重复写入，force=true 可重算全部。并发请求可能重复调用模型，但只会写入有效缺失记录一次（非强制模式）。
- 只允许管理员构建所属租户的文档；外部适配器的正文传输需要 confirm_external=true。客服可查本租户历史索引状态，客户和审批角色只看有效知识的状态，不返回向量原始值。草稿、停用、未来生效、其他租户均不参与检索。新建文档不能借用旧版本缓存。
- 启动时自动创建表，不修改原文、已有切片、工单或订单数据。索引需按版本主动构建，不在查询时自动上传或向量化文档。旧 profile 缓存保留以便切换回原配置，切片重建/删除时清除；本日不提供批量清理旧 profile 的功能。

## API 与检索

| 方法 | 路径 | 功能 |
| --- | --- | --- |
| GET | /api/v1/knowledge/{knowledge_id}/embeddings | 读取模型、维度、已缓存数、有效非零向量数、索引状态 |
| POST | /api/v1/knowledge/{knowledge_id}/embeddings | 管理员构建，参数 reason、force（默认 false）、confirm_external（默认 false） |
| GET | /api/v1/knowledge/search?q=货还没寄出想退钱&mode=semantic_hybrid | 支持新旧五种检索方式 |

- hybrid、bm25、tfidf 保留 Day 13 的计算和字段。
- semantic：只按当前模型缓存的非零向量余弦降序，默认阈值 0.55（可配置，不是概率）。模型失败、配置关闭、没有缓存或模拟查询未识别概念时，明确降级到 hybrid；正常语义检索无匹配时返回空列表。
- semantic_hybrid：用词项 RRF 排名作为第一路、向量余弦排名作为第二路，等权 RRF（k=60），两路候选并集；只有一路命中时保留该路贡献。纯语义命中允许没有正文词项交集，仍必须来自合法可用知识切片。只计算已有缓存的范围；部分覆盖时显示统计。
- 返回 items 保留文档、Chunk 及 Day 13 词项指标；新模式增加 semantic_score（未命中为 null）、semantic_rank、lexical_rank、semantic_rrf_score；纯语义命中词项名次为 null。兼容 vector_score 仍表示 TF-IDF，不能当作真实向量分数。
- 返回 retrieval 元数据：requested_mode、effective_mode、eligible_chunks、indexed_chunks、searchable_chunks、provider、model、min_similarity、fallback_reason。API 不暴露 base URL、Key 或原始向量。FAQ 同样返回该元数据，工作流检索节点记录在本租户 trace 中。实际引用仍关联原文版本和字符范围，不改变退款/工单确定性规则。

## 本地体验

停止旧 API、Worker，备份 SQLite 后直接将 ZIP 覆盖到 Day 13 项目根目录。无需安装新依赖、重新 seed 或改动原数据库。

在 backend 目录：
```powershell
.\.venv\Scripts\Activate.ps1
python -m pytest -q
python -m app.eval.semantic_eval --top-k 3
python -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

另一个终端在 frontend 目录：
```powershell
npm run dev
```

打开 Knowledge Center，选择管理员身份：
1. 导入一个新的演示知识文档（例如正文“未发货订单可申请退款。”，分类 refund），保存并发布。
2. 在知识版本表点击该文档的“查看（切片数量）”，在向量索引区域填入构建原因，点击“构建缺失向量”。默认模拟模型不需要 Key。
3. 搜索“货还没寄出想退钱”，分别选择混合 RRF（词项）、语义向量、词项 + 语义融合。模拟模型中“还没寄出”和“未发货”、“退钱”和“退款”属于相同概念，能够找到无词项交集的原文。
4. 观察向量覆盖率、相似度、两路融合得分、切片引用；用关键词不匹配的问题验证无命中。重复构建已缓存文档不会重复请求模型。
5. 如需在 FAQ/工作流使用向量检索，设置 RAG_DEFAULT_MODE=semantic_hybrid 后重启 API 与 Worker（另一个 backend 终端运行 `python -m app.worker`）。

## 离线评估

新脚本复用 Day 13 的 10 个虚构知识片段及 17 个查询。固定使用本地 mock，与真实服务配置无关，完全离线，不读写数据库。

Top 3 观测结果：

| 模式 | Hit@3 | Recall@3 | Precision@3 | MRR@3 | 无答案正确无命中 |
| --- | --- | --- | --- | --- | --- |
| 词项 hybrid | 85.71% | 85.71% | 30.95% | 0.8571 | 3/3 |
| semantic（mock，不支持时词项降级） | 100% | 100% | 35.71% | 0.9643 | 3/3 |
| semantic_hybrid（mock） | 100% | 100% | 35.71% | 1.0000 | 3/3 |

模拟概念字典明确覆盖了测试中的同义表述，因此该结果仅验证检索链路与示例行为，不能视为独立泛化评估或真实模型准确率。

## 当前边界

SQLite 缓存 + 逐切片余弦比对，不是专业 ANN 向量数据库；大语料需要下一阶段索引优化。同步构建为小规模演示，不含后台任务队列、限流和自动重试。真实向量模型未实网验证；默认 mock 是手工概念向量。阈值需按真实模型及业务数据另行校准。前端身份头仍是演示机制，生产环境需真实鉴权、隐私治理与安全审计。

## Git

```powershell
git add .env.example README.md docs/day14.md backend/app/core/config.py backend/app/db/schema.py backend/app/rag/embeddings.py backend/app/rag/semantic_search.py backend/app/services/embedding_service.py backend/app/services/knowledge_service.py backend/app/api/knowledge.py backend/app/api/router.py backend/app/workflow/service_graph.py backend/app/eval/semantic_eval.py backend/tests/test_embeddings.py frontend/src/pages/Knowledge.tsx
git diff --cached --stat
git commit -m "day14: add embedding providers and semantic vector retrieval"
git push origin main
```
