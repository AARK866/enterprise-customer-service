# Enterprise Customer Service & Ticket Agent

企业智能客服与工单 Agent。当前按 30 天迭代方式开发，每天完成一个可运行、可测试的小目标，并独立提交 Git。

## 技术栈

- Backend：Python 3.11+、FastAPI、Pydantic、SQLite
- Agent：LangGraph（后续工作流阶段使用）
- LLM：DeepSeek（可选；`MOCK_MODE=true` 时不需要 API Key）
- Frontend：React、TypeScript、Vite、Ant Design

## Windows 本地启动

### 1. 启动后端

在项目根目录打开 PowerShell：

```powershell
Copy-Item .env.example .env
Set-Location .\backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python -m app.scripts_seed
python -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

后端地址：`http://127.0.0.1:8000`

Swagger：`http://127.0.0.1:8000/docs`

### 2. 启动前端

另开一个 PowerShell 窗口，在项目根目录执行：

```powershell
Set-Location .\frontend
npm install
npm run dev
```

前端地址：`http://localhost:5173`

### 3. 运行测试

在项目根目录执行：

```powershell
Set-Location .\backend
python -m pytest -q
```

## Day 01：订单查询最小闭环

已实现：

- 自然语言订单查询：`POST /api/v1/chat`
- RESTful 订单查询：`GET /api/v1/orders/{order_id}`
- 订单号提取兼容“订单 O10001”和“订单O10001”两种写法
- 租户隔离与订单所有权校验
- 请求参数非空、长度校验
- 对应 API 集成测试

示例请求：

```powershell
Invoke-RestMethod -Method Post `
  -Uri "http://127.0.0.1:8000/api/v1/chat" `
  -Headers @{
    "x-user-id" = "U1001"
    "x-tenant-id" = "TENANT-DEMO"
    "x-user-role" = "customer"
  } `
  -ContentType "application/json" `
  -Body '{"message":"帮我查询订单O10001的状态和金额"}'
```

## 演示身份说明

当前 `x-user-id`、`x-tenant-id`、`x-user-role` 请求头仅用于本地演示和开发测试，不构成生产级身份认证。生产部署前必须接入可信认证系统，并从服务端认证上下文中确定用户、租户和角色，不能信任客户端自行声明的角色。

## Git 每日提交建议

每天完成代码和测试后，先检查变更，再提交并推送：

```powershell
git status
git add .
git commit -m "day01: implement order query MVP"
git push origin main
```

如果当前不是 `main` 分支，请先确认远端分支策略，不要直接把未验证的代码推送到团队主分支。


## Day 02：客户主动创建售后工单

已实现：

- `POST /api/v1/tickets`：客户主动创建售后工单。
- 支持关联订单与通用工单；关联订单时执行租户与所有权校验。
- 自动计算优先级、分配处理组、生成 SLA 截止时间。
- 对同一客户、订单和分类的未完成工单进行去重。
- Ticket Center 增加创建工单弹窗。
- 详见 `docs/day02.md`。

## Day 03：工单列表与详情查询

已实现：

- `GET /api/v1/tickets`：按当前身份权限查询工单列表。
- `GET /api/v1/tickets/{ticket_id}`：查询工单详情。
- 客户仅能查看自己的工单；客服和管理员只能查看本租户工单。
- 支持状态、优先级筛选，以及 `limit` / `offset` 分页。
- Ticket Center 增加客户切换、筛选和详情弹窗。
- 详见 `docs/day03.md`。

## Day 04：工单状态机与生命周期管理

- `PATCH /api/v1/tickets/{ticket_id}/status`：客服或管理员按状态机处理本租户工单。
- open → in_progress → resolved → closed，禁止越级和逆向流转。
- 校验预期旧状态、避免重复审计，使用 SQLite 事务保证状态和审计一致。
- 未解决工单（open/in_progress）均参与去重与总览统计。
- Ticket Center 新增演示客服角色和工单处理按钮。
- 修复已有的三处前端 TypeScript 构建问题。
- 详见 `docs/day04.md`。

## Day 05：物流查询与物流异常识别

- 新增只读 `GET /api/v1/orders/{order_id}/logistics`，返回物流快照、运单号及异常判断，复用订单权限校验。
- 聊天物流工具根据数据库记录判定：运输中达到 24 小时未更新或明确承运状态异常时，自动新建/复用 P2 物流工单。
- 正常运输、未发货、已签收、数据未知均不自动建单。
- 自动建单复用 Day 04 事务性去重，同一订单的未完成物流工单不重复创建。
- Agent Lab 增加结构化物流结果卡片和未发货、已签收演示案例。
- 本阶段使用现有 Mock 物流数据，无新依赖、无数据库迁移。详见 `docs/day05.md`。

## Day 06：退款资格校验与风险判断

- 新增只读 `GET /api/v1/orders/{order_id}/refund-assessment`，展示资格、规则版本、风险分数、命中原因及审批链；不创建工单或退款。
- 已支付且未发货、订单状态为 paid、金额有效、无历史退款记录时才具备自动退款基本资格；其余转人工核实或拦截重复退款。
- 风险分级：低风险模拟退款，中风险单级审批，高风险两级审批；不符合基本资格时不会生成可执行退款审批。
- LangGraph 与无 LangGraph 的 fallback 统一执行退款决策；退款写入与订单状态变更放在同一 SQLite 事务，审批后重新验证订单、金额和风险。
- Agent Lab 增加退款预检和风险结果卡片，Human Review / Refund Center 使用演示客服身份请求本租户数据。
- 本日无新依赖与数据库迁移，不连接真实支付渠道。需同时运行 API 和 Worker。详见 `docs/day06.md`。

## Day 07：模拟退款执行、幂等请求与退款状态管理

- `POST /api/v1/chat` 的退款请求支持可选 `Idempotency-Key`：同租户、同客户、同 Key、同请求复用原任务，变更请求内容返回 409。原有订单级退款唯一约束继续生效。
- 新增 `GET /api/v1/refunds/{refund_id}`、`PATCH /api/v1/refunds/{refund_id}/status`；列表支持按状态筛选。
- 模拟退款状态：accepted → processing → succeeded / failed；状态、订单支付状态及审计同一事务提交，禁止跳级与逆向流转。
- Agent Lab 保留同次请求的幂等 Key，可明确开启新请求；Refund Center 可查看详情、模拟处理结果及筛选状态。
- 新增一张退款请求幂等映射表，API 启动时自动建表，不删除或覆盖已有数据。退款总览金额仅统计模拟成功退款。
- 无新增依赖、未接入真实支付渠道。详见 `docs/day07.md`。

## Day 08：投诉识别、风险分级与工单升级

- 投诉风险使用可解释的本地规则，支持 P0/P1/P2/P3；结合客户等级、历史投诉次数、强投诉语言和数据库物流异常，安全隐患报告优先人工核实。
- 明确投诉或安全隐患报告与退款混合时，先创建/复用投诉工单，不自动执行退款。
- 新增只读投诉预检 `POST /api/v1/orders/{order_id}/complaint-assessment`，不创建任务或工单。
- 同一客户、订单的未完成投诉自动复用；更高风险时原单升级，SLA 不延长，优先级、处理组和审计同一事务提交。
- 新增客服升级接口 `PATCH /api/v1/tickets/{ticket_id}/priority`，支持预期优先级检查、升级原因和幂等重复操作。
- Agent Lab 增加投诉预检/结果卡片，Ticket Center 增加客服本租户投诉工单升级操作。
- 无新增数据库表和依赖；详见 `docs/day08.md`。

## Day 09：SLA 超时检测、工单预警与优先处理队列

- 实时统计待受理/处理中工单的 SLA：正常、即将超时（10 分钟内）、已超时和时间待核实。
- 客服/管理员本租户查询、筛选及分页。超时工单优先，其次按业务优先级与截止时间排序，不更改原工单优先级。
- 新增 SLA 预警表，扫描时按租户、工单、UTC 截止时间和级别去重；告警和审计在同一事务提交。
- Worker 约每 60 秒扫描，SLA Center 提供手动扫描、实时概览、优先队列与历史预警。
- 可选 `python -m app.scripts_sla_demo` 添加三张独立演示工单，不清空或修改已有数据。
- 无新依赖，新增表和索引启动时自动创建。未接入外部通知。详见 `docs/day09.md`。

## Day 10：人工审批权限与任务流转

- 人工审批按退款专员、客服主管角色分离，普通客服和管理员只读；按顺序审批，不允许自批或同一人包办两级。
- 审批意见、取消后续审批、恢复任务状态、事件和审计同一事务记录；重复决策返回 409。
- Worker 恢复前验证审批角色凭证和不同审批人，继续复检退款资格、金额及风险；旧版缺少角色凭证转人工核实。
- Human Review 增加演示角色切换、可审批筛选和审批意见；Agent Lab 增加带身份头的任务事件增量轮询。
- 任务详情和事件接口限制租户、客户所有权和退款审批角色范围。旧数据库启动时自动增加审批角色凭证列和索引。
- 无新增依赖，仍是模拟退款及演示身份。详见 `docs/day10.md`。

## Day 11：RAG 知识库管理与文档入库

- Knowledge Center 支持纯文本粘贴、UTF-8 TXT / Markdown 本地导入、不可变版本、草稿、发布和停用；发布新版本会事务性停用旧版本并写入审计。
- 知识库存储租户、文档标识、来源文件名和正文 SHA-256；管理员可管理、客服可看历史、客户仅查有效知识。
- 检索过滤租户、已发布状态与生效日期；加入中文字二元切分和零匹配排除。FAQ 无命中时明确缺少依据，引用仅对应实际返回的文档。
- Trace Explorer 改为当前租户客服/管理员查询，防止检索节点内容泄露。原表自动迁移，不清除已有知识，旧知识默认归入原演示租户。
- 本日仍是 SQLite 文档级轻量检索，无真实向量模型、PDF/DOCX 解析或自动发布。详见 `docs/day11.md`。

## Day 12：RAG 文档切片与 Chunk 管理

- 导入草稿时按最多 500 个 Unicode 字符、80 字符重叠切片；优先在句号、换行等边界截断，保留原始正文和可追溯偏移。
- 新增 knowledge_chunks 表，每个 Chunk 有稳定 ID、序号、原文位置、正文哈希和算法版本；原有知识在启动时自动补齐缺失切片。
- 每个文档版本的切片独立管理。发布前校验切片完整性，发布/停用仍遵守 Day 11 的事务和租户权限。
- 检索改为 Chunk 级匹配，FAQ 返回命中片段及文档版本、Chunk ID 和字符范围；工作流继续使用当前任务租户的有效知识。
- Knowledge Center 显示切片数量、正文、偏移和哈希；管理员可填写原因重建索引，重复重建无副作用。
- 无新增依赖，无需重新 seed。仍是本地轻量词项/Jaccard 检索，非真实 BM25 或 Embedding。详见 `docs/day12.md`。

## Day 13：BM25 检索算法与混合检索优化

- 使用真实 BM25（k1=1.5，b=0.75，正 IDF）计算片段词频、切片频率、平均长度和相关性；统计范围仅限当前租户及当前筛选后的有效切片。
- 中文采用重叠二元词项和小型业务短语词表，NFKC/casefold 统一全角、大小写；去除部分常见问候词。
- 使用稀疏 TF-IDF 余弦相似度替换原 Jaccard 近似，与 BM25 通过 RRF（k=60）融合；支持 hybrid、bm25、tfidf 三种预览排序方式。无正文词项匹配则不返回证据。
- Knowledge Center 展示两路得分与名次、RRF、命中词及 BM25 词频/IDF 贡献。FAQ / 工作流默认走混合检索，引用与文档权限保持不变。
- 新增独立固定语料检索评估：`python -m app.eval.rag_eval --top-k 3`（backend 目录），对比 Hit@K、Recall@K、Precision@K、MRR@K、无答案拒答准确率。
- 无新增依赖、数据库迁移或重新 seed；TF-IDF 是稀疏词项向量，不是真实语义 Embedding。详见 `docs/day13.md`。

## Day 14：Embedding 与向量检索

- 新增可配置的 Embedding 适配器：默认本地固定概念向量模拟（无需 Key，非训练模型）；可通过环境变量显式接入 OpenAI-compatible Embeddings HTTP 服务。
- 新增 knowledge_embeddings 缓存表，按文档切片、正文 SHA-256 和模型配置隔离；管理员主动构建或重算，结果验证后与审计原子提交。重建切片可自动清理失效向量。
- Knowledge Center 展示向量索引覆盖率、可匹配数、模型及维度，并支持 semantic（向量余弦）和 semantic_hybrid（词项+向量 RRF）。向量不可用时降级为 Day 13 的混合词项检索。FAQ/工作流可用 RAG_DEFAULT_MODE=semantic_hybrid 明确启用。
- 向量搜索只使用当前租户已发布、已生效且符合过滤范围的有效切片；禁止默认将用户文档发送到外部模型，外部索引构建须管理员明确确认。
- 新增固定语料模拟向量评估 `python -m app.eval.semantic_eval --top-k 3`。真实模型需要自行配置；无新依赖，自动建表、不重新 seed。详见 `docs/day14.md`。

## Day 15：向量索引优化、RAG 重排序与上下文

- SQLite 向量缓存增加模型 profile/维度/切片 ID 复合索引，SQL 预筛失效哈希和不匹配维度；增强检索使用受限 Top-K 堆筛选候选（仍是精确扫描，不是 ANN）。
- 在既有五种模式之上新增可选规则重排：结合初检相对分数、查询词覆盖率、语义相似度和完整短语命中；低相关过滤、相同正文去重、高重叠的同版本片段去重。
- 上下文组装保留文档版本、Chunk ID 及原文偏移；移除相邻片段重复区间，最多 4 个来源、默认 1200 正文字符，超预算跳过整段，不硬截断。
- 前端检索预览增二次排序开关、候选统计、证据分、排名变化及上下文预览；FAQ/Agent 默认启用增强检索，可通过 RAG_RERANK_ENABLED=false 恢复旧排序。
- 离线对比脚本 `python -m app.eval.evidence_eval --top-k 3`；无新依赖，启动自动建索引，无须重新 seed。详见 `docs/day15.md`。

## Day 16：RAG 回答生成与引用可靠性

- FAQ 使用多条 Day 15 上下文证据，按查询词覆盖率或完整 Chunk 语义分进行二次证据检查，并对明显可疑指令进行启发式屏蔽。缺少依据、上下文超预算或引用失效时明确拒答。
- 默认以本地可核验原文片段组装回答；可显式配置 RAG_ANSWER_MODEL_ENABLED=true 且 MOCK_MODE=false，使用现有 LLM 选择证据编号。模型自由文字、非法编号、重复编号或无效 JSON 不会进入回答，失败降级为本地证据组装。
- 回答保留 answer/citations 兼容字段，增加 answer_status、answer_parts、answer_generation。原文片段在选择前后核验本租户、发布/生效状态、版本、字符范围和哈希。
- 新增只读引用回查接口 GET /api/v1/knowledge/{knowledge_id}/citation，Agent Lab 展示分段回答、引用和实时原文核验。
- 新增独立临时 SQLite 问答评估 `python -m app.eval.answer_eval`；无新依赖或数据库迁移。详见 `docs/day16.md`。
