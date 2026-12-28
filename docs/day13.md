# Day 13：BM25 检索算法与混合检索优化

## 今日目标

在 Day 12 已有 Chunk、精确引用和文档生命周期的基础上，实现可解释、可复现的两路本地检索。

## 算法与设计

1. **词项提取**：`app/rag/tokenizer.py` 使用 NFKC + casefold 统一全角和大小写；英文、数字及下划线保持完整词；连续汉字采用重叠二元词项，加上固定业务短语词表（例如“电子发票”“人工审核”）。剔除少量常见问候/填充词。该方案不依赖第三方中文分词包，不是完整的自然语言分词或同义词扩展。单字只在独立汉字 span 中产生词项。
2. **BM25**：`app/rag/lexical.py` 从全部符合权限、发布、生效及分类/产品过滤的切片构建一次查询语料统计，包含没有命中词的切片。N 是切片数，df 是包含该词的切片数，dl 是切片词项数，avgdl 是平均切片词项数。每个唯一查询词贡献一次：
   - IDF = ln(1 + (N - df + 0.5)/(df + 0.5))
   - score = Σ IDF × tf × (k1 + 1) / (tf + k1 × (1 - b + b × dl/avgdl))
   - 固定 k1=1.5，b=0.75。高频词饱和，稀有词权重提高，长片段按长度归一化。
3. **TF-IDF 余弦**：在同一授权语料内用平滑 IDF = ln((N+1)/(df+1))+1 和次线性 TF = 1+ln(tf) 构造稀疏词项向量；按余弦相似度计算。查询中完全不在语料中的词不进入向量。不是模型 Embedding，不使用网络。
4. **RRF**：`app/rag/hybrid.py` 分别按 BM25、TF-IDF 降序排名，相同分数共享名次；默认融合得分为 1/(60+BM25 rank)+1/(60+TF-IDF rank)，按融合分数降序排列，依次用 BM25、TF-IDF、Chunk ID 稳定打破平局。原始浮点参与排序，页面只对展示值舍入。
5. **证据与边界**：没有正文词项交集就不进入任何排名，标题和关键词元数据不单独形成证据；结果仍是原文 Chunk 与文档版本。不改动退款、审批、投诉、工单确定性规则。FAQ 与业务 Agent 保持默认 hybrid。所有语料统计均在租户、生命周期和过滤条件之后计算；不同筛选条件的 BM25 值不宜直接比较。

## API

`GET /api/v1/knowledge/search?q=电子发票如何申请&mode=hybrid&top_n=5`

可选 mode：`hybrid`（默认）、`bm25`、`tfidf`；非法值返回 422。原有 category、product_type、top_n、身份头继续生效。

返回 items[] 保留 Day 12 文档和切片信息，新增：

| 字段 | 含义 |
| --- | --- |
| bm25_score | BM25 相关性分数（原字段现使用真实公式） |
| tfidf_score | 稀疏 TF-IDF 余弦相似度（0–1） |
| vector_score | 兼容字段，等同 tfidf_score，并非稠密语义向量 |
| bm25_rank / tfidf_rank | 两路排序名次，相同分数同名次 |
| rrf_score | 两路倒数名次融合分数 |
| rerank_score | 当前 mode 的排序分数；hybrid 时等同 rrf_score |
| ranking_mode | 当前排序方式 |
| corpus_size / avg_chunk_tokens | 筛选后语料切片数 / 平均词项数 |
| matched_term_count / matched_terms | 正文命中词总数 / 展示的前 20 词 |
| term_details | 展示词的 TF、DF、IDF、BM25 贡献（最多 20 项，不截断实际参与评分的词） |

BM25、TF-IDF、RRF 的量纲不同，不直接比较数值大小。FAQ 引用字段不变，仍精确关联 Chunk ID、版本与原文字符范围。

## 离线检索评估

在 backend 目录执行：

```powershell
python -m app.eval.rag_eval --top-k 3
python -m app.eval.rag_eval --mode hybrid --top-k 5
```

该脚本使用固定的 10 个虚构客服知识片段、17 个手工标注查询（14 个可回答、3 个无答案），不读取或修改用户数据库。命中率、召回率、精确率与 MRR 只在可回答查询上计算，Precision@K 按 K 作分母（即使返回不足 K 条）。无答案查询单独统计没有返回候选的比例。输出逐题预期 ID、检索 ID 和汇总指标。

本日固定样例在 K=3 上三个模式均为：
- Hit@3 = 12/14 ≈ 85.71%
- Recall@3 ≈ 85.71%
- Precision@3 ≈ 30.95%
- MRR@3 ≈ 0.8571
- 无答案正确无命中 = 3/3

这不是生产检索准确率，也不证明融合优于单路。词项完全不同的同义改写（如“货还没寄出想退钱”与“未发货可申请全额退款”）仍可能漏检，后续通过真实语义向量和扩大评估集改善。

## 运行体验

先停止旧 API、Worker，覆盖 ZIP 到 Day 12 项目根目录。无需重新 seed，不需修改 requirements 或 npm 依赖。

后端：
```powershell
.\.venv\Scripts\Activate.ps1
python -m pytest -q
python -m app.eval.rag_eval --top-k 3
python -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

另一个终端在 frontend 目录：
```powershell
npm run dev
```

打开 Knowledge Center，输入“电子发票怎么开”，分别选择混合 RRF、BM25、TF-IDF 余弦并检索；查看排序、语料大小、匹配词，并展开得分解释。工作流有关任务仍需要原 Worker（`python -m app.worker`）。

## 实现边界

本日语料统计按请求在内存中构建，适合小型演示知识库，无持久化倒排索引、增量缓存、真正语义 Embedding、跨 Chunk 去重或学习型重排序。两种词项算法相关性较高，不能代替语义检索；没有真实 Embedding 模型调用。身份仍是演示请求头，不宜部署到生产。

## Git

```powershell
git add README.md docs/day13.md backend/app/api/knowledge.py backend/app/rag/tokenizer.py backend/app/rag/lexical.py backend/app/rag/hybrid.py backend/app/eval/rag_eval.py backend/tests/test_rag_retrieval.py frontend/src/pages/Knowledge.tsx
git diff --cached --stat
git commit -m "day13: implement BM25 and hybrid retrieval evaluation"
git push origin main
```
