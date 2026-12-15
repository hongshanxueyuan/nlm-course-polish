---
name: nlm-course-polish
description: 用两阶段分析为 NLM 课程设计题后互动，按章节隔离处理，并在明确要求时更新 Studio。
---

# 课程互动优化

整课预分析 agent 在独立上下文中读取一次课程快照；协调方只通过脚本保存和处理快照、读取任务清单与章节结果。章节 agent 每次只读取自己的章节包。互动建议与平台写入分开处理。

只处理在线训战单元中最后一道题之后的互动：已有一个或多个可确认的互动时，将它们全部替换成方案中的一个新互动；没有互动时追加一个。替换范围包括课程满意度组件，但不包括题间互动、题目和非互动组件。保留题目、题间互动、题后非互动组件及其相对顺序；保持非目标节、独立满意度调查章和其他章节不变。无法确认组件类型或题后边界时停止该节并报告，不猜测。报告中的建议不代表已执行操作。不要读取、设计、统计或修改作业，不处理习题及考试。

## 工作流程

1. **定位课程并采集实时来源。** 在本 skill 目录使用 Python 3.10 或更新版本运行：

       python -m scripts.nlm_course_polish locate <HTTPS 课程地址> --work-root <工作区>

   记录完整 course key、tenant、Studio/LMS 地址和返回的工作目录。按[课程来源采集](references/collect-mcp.md)保存两份新鲜 MCP 来源，然后运行：

       python -m scripts.nlm_course_polish run <课程地址> --work-root <工作区>

   完成条件：返回 `analysis_required`，本次 `analysis-input.json` 已生成，课程身份、来源环境及 Studio 结构核验通过。缺少 `requests` 时安装 `requirements.txt`；认证只从环境变量或当前会话提供，不能把凭据写进产物。

2. **整课预分析。** 按[agent 交接约定](references/subagent-analysis.md)中的整课预分析流程创建独立上下文。只提供本次用户要求、`analysis-input.json`、`prompts/course-preanalysis.txt` 的绝对路径和工作目录。完成条件：`course-diagnostic.md` 与 `preanalysis.json` 存在；指纹与快照一致且覆盖全部章和节。预分析只做课程诊断与分类，不生成互动或修改平台。

3. **生成隔离的章节包。** 运行：

       python -m scripts.nlm_course_polish prepare-chapters <课程地址> --work-root <工作区>

   脚本会校验预分析，再写入 `chapter-jobs.json` 和各章节的独立 `chapter-input.json`。完成条件：清单覆盖 Studio 中的全部章节，生成包与当前快照及预分析一致；清单按课程顺序列出批次，每批最多三个章节。

4. **逐批设计互动。** 按[agent 交接约定](references/subagent-analysis.md)中的章节派遣流程，严格按清单批次顺序运行；每批最多三个任务，等当前批次全部结束后再启动下一批。只向各 agent 提供自己的章节包、互动提示词、工作流与方案格式参考及两个指定输出路径。不得传整课快照、预分析、总清单或其他章节路径。失败或未返回时保留缺失状态，不代写成功结果。所有批次中的任务都返回或明确结束后，才进入汇总和任何写入流程。

5. **汇总独立章节结果。** 运行：

       python -m scripts.nlm_course_polish aggregate <课程地址> --work-root <工作区>

   脚本会重新核对共享快照、预分析、章节包和清单，并逐章校验所有权、指纹、覆盖、互动字段和唯一 ID。单章缺失、过期、失败或无效时，应在其余章节安全的前提下继续汇总；不要把这些状态解释成没有互动需求。共享来源、清单或最终方案损坏时停止并说明原因。完成条件：检查 `aggregation.json` 与 `design-report.md` 中每章和每节的状态及原因；若至少有一个互动通过本地校验，则存在 `proposed-plan.json`，否则明确报告没有生成方案。

6. **离线校验方案。** 所有章节分析批次结束并完成汇总后，有方案时运行：

       python -m scripts.nlm_course_polish validate <课程地址> --work-root <工作区> --plan <工作目录>/proposed-plan.json

   该命令只检查本地快照、聚合状态和方案，不访问或修改平台。校验失败时修复产物并重新汇总、校验；无法修复时报告具体原因并停止。只有返回 `valid` 后，才可进入 `run --plan`。

7. **按用户要求决定是否写入。** 用户没有明确要求修改或发布课程时，在汇报方案后停止。用户明确要求时，确认所有分析批次已结束、`aggregate` 已生成方案且 `validate` 返回 `valid`，然后运行：

       python -m scripts.nlm_course_polish run <课程地址> --work-root <工作区> --plan <工作目录>/proposed-plan.json

   命令会在连接 Studio 前再次检查本地快照、聚合摘要和方案，再核对实时课程身份、结构、来源指纹及字幕页序。部分方案只可跳过其逐节状态明确标记为跳过、失败、未分类或来源不可用且没有可执行互动的小节；身份、Studio 结构、目标归属和每次写入后的回读仍须确认。逐个处理题后组件，并串行完成保存、回读和发布。只有新互动内容与最终组件顺序都确认后才发布该目标；失败或未确认的目标不发布，其他独立目标继续处理。重跑前按检查点和当前 Studio 状态对账；旧版单讨论删除记录只在状态可安全还原时迁移，否则停止并报告。

8. **汇报结果。** 返回整课诊断、汇总方案和聚合状态的路径，说明互动类型及数量、每章讨论数量、被跳过/失败/未分类/来源不可用的章节与原因；若有写入，再报告各目标的 Studio 发布状态和未完成项。除非用户要求查看详情，不输出完整课程快照、报告或方案。不要输出凭据或令牌。

完整的输入与状态契约见[章节工作流](references/chapter-workflow.md)；agent 分工见[交接约定](references/subagent-analysis.md)；互动 JSON 与执行约束见[方案格式](references/analysis-plan.md)。
