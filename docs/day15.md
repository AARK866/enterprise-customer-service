# Day 15：向量索引优化与 RAG 重排序

## 实现目标

保持 Day 14 的五种检索方式、向量配置、权限和知识引用，改善候选规模与重复文本问题。新增可解释、可关闭的规则重排序和有限正文预算的证据组装，尚未使用 ANN 或神经网络 Cross-Encoder。

## 1. 向量索引与候选

- 启动自动创建 `idx_knowledge_embeddings_profile_dimensions`，索引字段 (profile_key, dimensions, chunk_id)。
- 缓存查询先按租户、模型、维度、切片 ID 和保存的正文哈希过滤（200 个 ID 一批），只读取必要字段，游标逐条解析；仍检查实际片段 SHA-256、数值和维度。索引优化不改变向量缓存格式。
- 所有检索结果还需通过父文档 substring 校验：片段的 Unicode 字符范围必须对应原文内容，不返回人工损坏或越界的切片。管理员仍可在管理界面查看、重建损坏切片。该检查有额外 SQL 字符串比较开销。
- 增强模式的每路候选上限为 min(100,max(20,top_n×5))。稠密路全量精确计算余弦，用有界 Top-K 堆保留超过相似度阈值的候选；词项路保留前 K，semantic_hybrid 合并两路候选（至多 2K）。保留全语料 BM25 统计与词项名次，未入候选的稠密路排名不参与融合；候选截断可能漏掉较低初检排名的证据。
- 原始模式（rerank=false）保留 Day 14 排序，不截断每路候选再融合。本日没有引入 ANN、向量数据库、持久化内存索引或声明延迟提升百分比；仍需读取全授权语料及有效向量，较大语料需后续优化。

## 2. 二次排序与筛选

`app/rag/evidence.py` 使用当前查询正文词项覆盖率 C（交集/唯一查询词项数）、向量相似度 S（没命中为 0）、完整查询短语命中 P（NFKC、大小写归一、去首尾常见标点，至少三个字符，0 或 1）以及初检相对分数 R（当前候选初检分/最高初检分）。

- 证据强度 E = max(C, S, P)。默认 E < 0.20 的候选过滤；可用 RAG_MIN_EVIDENCE_STRENGTH 修改。
- 二次得分 = 0.60 × R + 0.30 × max(C,S) + 0.10 × P。初检排序相同或二次分数相同依旧稳定处理。原 rerank_score 字段仍保存 Day 14 初检排序分，evidence_score 是新增的最终规则分。
- 先过滤，再按证据分排序；去掉归一化正文完全相同的重复内容（可跨文档），同一文档版本的两个片段重叠范围达到较短片段的 65% 时也视为重复。常规 80 字符重叠的相邻长片段保留，不将不同版本或数值内容仅凭相似就合并。
- 纯语义候选允许零词项交集；模型不可用时降级到词项检索，增强模式若开启仍执行本地筛选和去重。不把相关性得分解释为置信概率或真实声明核验；规则可能漏检、误排，需要配置阈值和业务评估。

## 3. 证据上下文组装

- 返回选中证据的 id、document_key、title、version、effective_from、chunk_id、chunk_index、start_offset、end_offset、content。
- 以同一文档版本为单位计算已采纳区间的并集，后到的片段只保留未覆盖的区间；一个 Chunk 可生成多个不重叠上下文片段，且每段内容严格等于原文的 Unicode 字符子串。
- 默认不超过 4 个来源 Chunk、1200 个正文字符（不是模型 token 数，不含 JSON、订单等其他字段的长度）；某整个来源的未覆盖正文无法放入预算则跳过，再尝试后续候选，不为填满预算任意截断。不同文档只有正文完全一致才做上下文去重。
- 业务工作流检索节点记录 knowledge_context，非 Mock 的解释模型仅接收其 items，不再发送所有原始命中片段；确定性退款、审批和工单规则不变。FAQ 仍返回最佳原始证据片段及其精确引用，不跨片段拼接答案。原提示保持知识是参考数据且不得执行其中指令；这不是完整的提示注入防护。

## 4. API 与配置

`GET /api/v1/knowledge/search?q=退款政策&mode=semantic_hybrid&top_n=5&rerank=true`

- 新增 rerank 布尔参数，默认 false（兼容之前的 API）。Knowledge Center 开关默认打开，方便对比原始和增强排序。
- 原有 items、retrieval 字段保持，新增 context（正文预览，搜索接口 top_n=5 时的预览与实际业务流程 top_n=4 可能不同）。
- 增强模式 items 增加 initial_rank、initial_score、query_coverage、phrase_match、evidence_strength、evidence_score、evidence_rank；原始模式没有这些字段。
- retrieval 新增 rerank_enabled、candidate_limit_per_channel、candidate_count、filtered_low_relevance、deduplicated、returned_chunks、min_evidence_strength。candidate_count 表示实际进入二次排序的候选数；原始模式为返回的一阶段结果数。过滤/去重和 Top-N 都可能减少返回数。
- context 含 items、budget_chars、used_chars、max_source_chunks、source_chunks、fragment_count、overlap_removed_chars（含完整重复片段）、omitted_chunks、budget_skipped_chunks。
- FAQ 与业务 Agent 默认开启二次排序，真实向量默认模式仍遵循 RAG_DEFAULT_MODE（Day 14 默认 hybrid）。如要关闭或调参，在根目录 .env 添加：
```dotenv
RAG_RERANK_ENABLED=true
RAG_MIN_EVIDENCE_STRENGTH=0.20
RAG_CONTEXT_CHARS=1200
```
重启 API 与 Worker；现有 .env 不需要覆盖。配置的外部 Embedding 服务仍只按 Day 14 规则使用。

## 5. 离线评估

```powershell
python -m app.eval.evidence_eval --top-k 3
```

复用 Day 14 的固定模拟向量、10 个虚构知识片段和 17 个查询，无数据库读写或外部模型调用。原始 semantic_hybrid 和增强 semantic_hybrid 在 K=3 均得到 Recall@3=100%、Precision@3=35.71%、MRR@3=1.0、3/3 无答案正确无命中；小样本上的检索指标没有进一步提升，不构成泛化或真实模型准确率证明。

另一个受控重复场景包含两个 500 字符的相邻片段（80 字符重叠）和一条 500 字符的重复正文。初始 3 个片段、1500 正文字符，重排序去除 1 个重复片段，上下文再移除 80 字符重叠，最终保留 920 字符（减少约 38.67%）。该比例只属于这个受控例子，不是实际业务平均节省量或模型 token 降幅。

## 6. 本地运行

先停止旧 API、Worker，备份 SQLite，直接解压 Day 15 ZIP 到 Day 14 项目根目录。无新依赖，不重新 seed。

backend 目录：
```powershell
.\.venv\Scripts\Activate.ps1
python -m pytest -q
python -m app.eval.evidence_eval --top-k 3
python -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

另一个终端 frontend 目录：
```powershell
npm run dev
```

打开 Knowledge Center，输入“退款政策”，对比关闭/开启“二次排序与去重”。导入两份内容相同但文档标识不同的演示知识并发布，可观察候选统计和去重；长文档相邻命中可观察正文预算和偏移。展开 Agent 知识上下文预览可见实际片段。工作流任务还需要运行原 Worker（`python -m app.worker`）。

当前仍是小规模 SQLite 演示系统和规则重排，不是生产级混合检索平台。未做真实外部模型压力测试、浏览器交互测试和 token 预算控制；身份请求头仍是演示方式，不宜传入真实敏感业务数据。

## Git

```powershell
git add .env.example README.md docs/day15.md backend/app/core/config.py backend/app/db/schema.py backend/app/services/embedding_service.py backend/app/services/knowledge_service.py backend/app/rag/evidence.py backend/app/rag/semantic_search.py backend/app/api/knowledge.py backend/app/api/router.py backend/app/workflow/service_graph.py backend/app/eval/evidence_eval.py backend/tests/test_evidence.py frontend/src/pages/Knowledge.tsx
git diff --cached --stat
git commit -m "day15: optimize retrieval candidates and rerank evidence context"
git push origin main
```
