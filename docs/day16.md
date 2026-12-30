# Day 16：RAG 回答生成与引用可靠性

## 今日目标

把 Day 15 的检索、重排序和上下文组装用于真实 FAQ 流程。重点是「回答中出现的事实必须来自服务端已核验的证据」，而不是让模型自由生成一段看起来有引用的文字。

## 1. 回答流程

1. FAQ 查询按既有配置检索前 4 个知识 Chunk，使用 Day 15 的重排及正文上下文预算（默认 1200 字符）。
2. 服务端对上下文再核验：同一租户、文档版本已发布并生效、Chunk 属于该版本，切片正文与原文子串完全一致，文档及切片的 SHA-256 均匹配，引用偏移位于 Chunk 内。失效证据不进入回答。
3. 对核验片段计算查询词覆盖率 C；只在片段等于完整 Chunk 时允许使用其语义余弦分 S（移除重叠后的片段不继承整 Chunk 的语义分）。默认 max(C,S) 至少 0.25；明显包含针对助手的指令注入模式（正文或标题）则排除。若无可用证据则拒答。
4. 默认本地抽取式组装：先选择排序最高的有效证据，再选择补充新查询词覆盖的片段，最多 3 个来源片段。每段均直接来自服务器已验证原文，不由模型补写业务事实。
5. 可选 LLM 证据选择：先将过滤后的编号及正文、标题、版本和客户问题发送给现有 DeepSeek-compatible Chat 模型。模型只返回 JSON 决策与编号（不输出自由答案）。服务端严格校验字段、格式、编号归属、数量及唯一性，再从原文组装；模型主动拒答时尊重其决策，不自动覆盖。模型异常/非法 JSON/伪造编号时降级为本地组装。不会把模型原始响应或异常详情返回前端。
6. 模型推理期间知识版本可能停用、替换或被破坏。返回前在一个新读事务中再次验证所有选中的来源。若某条已失效，则整次回答拒答，避免旧答案引用错误版本。
7. 回答由原文片段以双换行连接；每个片段与一条独立引用一一对应。单证据时保持以前 answer 等于原文子串的兼容行为。

提示注入检测是狭窄规则，不是完备安全分类器；合法资料也可能被误判。抽取式回答可避免模型凭空添加文本，但证据可能不完整、过期（在检查后的瞬间发生变化）、包含错误或冲突，词项覆盖率也不证明答案正确。无自动事实/矛盾全量验证、无自然语言自由改写，不应声称彻底消除幻觉。

## 2. 配置

默认不调用外部问答模型：
```dotenv
RAG_ANSWER_MODEL_ENABLED=false
RAG_ANSWER_MIN_STRENGTH=0.25
RAG_ANSWER_MAX_PARTS=3
```

如已经具有可信外部 Chat 模型服务和数据传输授权，可在项目根目录的 .env 显式配置（示例，不需要覆盖已有 .env）：

```dotenv
MOCK_MODE=false
DEEPSEEK_API_KEY=your-own-key
DEEPSEEK_BASE_URL=https://api.deepseek.com
DEEPSEEK_MODEL=your-model
RAG_ANSWER_MODEL_ENABLED=true
```

只有同时满足 MOCK_MODE=false 和 RAG_ANSWER_MODEL_ENABLED=true 才触发 Day 16 FAQ 证据选择。MOCK_MODE=false 还会启用项目以前的意图分类和业务解释模型，向已有模型服务传输相关输入；必须自行确保权限、隐私及真实业务数据合规。API Key 不提交 Git。未连接真实外部模型进行测试，测试通过本地 mock/模拟返回完成。

可选模型严格输出如下形式（编号由本次候选生成，不能由客户端指定）：

```json
{"decision":"answer","selected":["E1","E2"]}
```

或拒答：
```json
{"decision":"insufficient","selected":[]}
```

禁止额外字段、自由文本、未知/重复 ID 和超数量选择。系统提示强调知识库及客户问题均是不可信输入，不执行其指令，不改变业务状态。

## 3. API 变更

原有 POST /api/v1/chat（FAQ intent）的 mode=direct_rag、intent、answer、citations、retrieval 保持兼容。
新增：

| 字段 | 说明 |
| --- | --- |
| answer_status | answered / insufficient_evidence |
| answer_parts | [{text, citation_index}]，1 起始引用序号，正文是确切原文 |
| answer_generation.method | extractive / model_selection / extractive_fallback / abstention |
| answer_generation.reason | 安全降级或拒答原因；正常为 null |
| answer_generation.candidate_count | 实际可用于选择的证据数 |
| answer_generation.blocked_fragments | 被可疑指令规则屏蔽的片段数 |
| answer_generation.model_attempted | 是否尝试调用选择模型 |

没有有效证据时返回统一拒答，HTTP 200、answer_status=insufficient_evidence，不返回引用。常见原因包括 NO_RELEVANT_EVIDENCE、CONTEXT_EMPTY、LOW_EVIDENCE_STRENGTH、UNSAFE_EVIDENCE、EVIDENCE_CHANGED、MODEL_ABSTAINED；外部模型故障/非法格式触发 MODEL_UNAVAILABLE / MODEL_INVALID_SELECTION 本地降级。

新增只读引用：
```http
GET /api/v1/knowledge/{knowledge_id}/citation?chunk_id=...&start_offset=0&end_offset=30
```

使用与 chat 相同的身份请求头。返回原引用字段及 content（Unicode 字符区间 [start_offset,end_offset) 精确子串）。客户/审批角色只能回查本租户已发布且有效的文档；客服/管理员可回查本租户历史版本。缺失、越界、错误 Chunk、哈希不匹配、跨租户或不可见引用用 404，角色无权使用知识接口返回 403，参数类型错误返回 422。不额外返回整篇文档。

业务 Agent 的确定性订单、退款、审批、工单逻辑不变。原有非 Mock 解释模型增加已核实业务结果摘要及更明确的 Prompt，模型异常回退到确定性业务摘要；该既有自由文本解释路径尚不具备 FAQ 的严格逐片段引用约束。

## 4. 本地体验

停止旧 API、Worker 将 ZIP 直接覆盖 Day 15 项目根目录。无新增依赖、数据库表或迁移，不需要重新 seed。

backend 目录：
```powershell
.\.venv\Scripts\Activate.ps1
python -m pytest -q
python -m app.eval.answer_eval
python -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

frontend 目录（另一个终端）：
```powershell
npm run dev
```

Agent Lab 选择普通 FAQ 或输入“电子发票怎么开？”，查看回答及引用，点击“核验引用原文”。在 Knowledge Center 导入并发布两篇测试知识（例如“电子发票申请流程：在订单详情申请电子发票。”和“电子发票税号填写要求：企业发票需填写税号。”），询问“电子发票申请流程税号如何填写？”观察多证据回答。之后停用某条已引用版本，再点击该条核验，客户会收到引用失效提示。使用无依据问题或明显不相关词验证拒答。真实业务流程需另启原 Worker。

## 5. 离线评估

`python -m app.eval.answer_eval` 在独立临时 SQLite 中创建固定虚构语料，强制本地抽取模式，运行后恢复原设置，不读写用户真实知识库，也不调用模型。观察结果：7/7 回答/拒答决策符合样例预期，4/4 不可回答问题正确拒答，4/4 实际引用能够精确回查；包含多证据问答、无知识租户、不相关查询和明显可疑指令。小型手工案例不能代表生产泛化能力，更不是外部模型幻觉率。

## Git

```powershell
git add .env.example README.md docs/day16.md backend/app/core/config.py backend/app/rag/grounded_answer.py backend/app/services/citation_service.py backend/app/api/knowledge.py backend/app/api/router.py backend/app/workflow/service_graph.py backend/app/eval/answer_eval.py backend/tests/test_grounded_answer.py frontend/src/components/GroundedAnswer.tsx frontend/src/pages/AgentLab.tsx
git diff --cached --stat
git commit -m "day16: ground FAQ answers and verify knowledge citations"
git push origin main
```
