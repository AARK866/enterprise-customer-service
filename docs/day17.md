# Day 17 · FAQ 离线回归与失败案例复测

解压到 Day 16 根目录。使用已有 backend 虚拟环境，无需迁移、重新导入数据或启动服务器。在 backend 目录运行以下命令。

```powershell
python -m app.eval.quality --k 1
python -m app.eval.quality --k 4 --strict
python -m pytest -q
```

第一轮限制到一条结果，Q01 询问发票流程和税号，只能查到其中一篇。第二轮恢复 FAQ 默认的四条上限，检查 recovered 是否包含 Q01。实验不会调整线上检索参数。--strict 在存在失败案例时返回退出码 1，便于 CI 检查。普通模式仍会记录失败。

每次命令打印报告路径。默认在用户主目录的 .ticket-agent/quality 下按数据集内容指纹分组，保留各次 JSON。用 --out 指定目录。同组按运行序号与上次对比，首次失败均计入 newly_failed。still_failing 为连续失败，recovered 为上次失败本次通过。修改数据集会开启新组，请在同一组内对比代码或检索参数变化。请串行运行。

## 怎么排查

在 rows 中按 bad_cases 的编号查找问题。先看 ranked、missing_docs 判断是否漏检，再比对 expected_sources、actual_sources 和 missing_terms。若出现 false_answer 或 false_abstention，结合 reason 检查证据门槛。invalid_citation 表示回查内容不一致。修正检索、切片或回答策略后在同一组复跑并核对 recovered，同时检查 newly_failed。数据库或回查抛出异常时命令会失败，需先排除异常再生成报告。

## 指标

- 8 个可回答样例按题平均。Hit@K 统计前 K 个切片中至少命中一个标注文档的问题占比。Recall@K 按去重文档计算每题找回的标注比例。MRR@K 使用首个相关切片排名的倒数，未命中记零。
- term_coverage 为答案包含的标注短语比例，拒答记零。decision_accuracy 只判断是否应该回答，覆盖全部 14 题。correct_abstention_rate 仅统计 6 道负例。citation_replay_rate 以实际引用条数为分母。没有分母时显示 null。
- 通过需要找全标注文档、回答决策正确、回答包含所有标注短语、引用来源集合与预期一致且回查通过。额外检索候选不直接扣分。短语匹配无法判断语义正确性。

## 扩展

复制 app/eval/quality_cases.json，使用 --dataset 文件路径。passages 每项按租户、文档键、正文填写。cases 使用唯一 id、tenant、question、sources 文档键数组、terms 必需短语数组。拒答题的两个数组均为空。使用虚构或脱敏数据，报告包含问题及回答原文。

沿用 Day 16 临时 SQLite、本地 hybrid 重排和抽取式回答。只在独立命令进程中运行，评估期间临时修改全局设置。未连接真实模型，不收集在线会话。样例分数仅用于回归对比。
