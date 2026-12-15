---
name: nlm-course-polish
description: 用两阶段分析为 NLM 课程设计题后互动，按章节隔离处理，并在明确要求时更新 Studio。
---

# 课程互动优化

整课预分析 agent 在独立上下文中读取一次课程快照；协调方只通过脚本保存和处理快照、读取任务清单与章节结果。章节 agent 每次只读取自己的章节包。互动建议与平台写入分开处理。

只处理在线训战单元中的题后互动：目标 discussion 存在时替换最后一个；没有题后互动时补充。已有非 discussion 互动且没有目标 discussion 时保留现状。课程满意度调查虽然不计入业务互动数量，在此流程中仍占用既有互动位置。保留课程结构及其他组件的内容与相对顺序。报告中的建议不代表已执行操作。不要读取、设计、统计或修改作业，不处理习题及考试。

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

4. **逐批设计互动。** 按[agent 交接约定](references/subagent-analysis.md)中的章节派遣流程，严格按清单批次顺序运行；每批最多三个任务，等当前批次全部结束后再启动下一批。只向各 agent 提供自己的章节包、互动提示词、工作流与方案格式参考及两个指定输出路径。不得传整课快照、预分析、总清单或其他章节路径。失败或未返回时保留缺失状态，不代写成功结果。

5. **汇总独立章节结果。** 运行：

       python -m scripts.nlm_course_polish aggregate <课程地址> --work-root <工作区>

   脚本会重新核对共享快照、预分析、章节包和清单，并逐章校验所有权、指纹、覆盖、互动字段和唯一 ID。单章缺失、过期、失败或无效时，应在其余章节安全的前提下继续汇总；不要把这些状态解释成没有互动需求。共享来源、清单或最终方案损坏时停止并说明原因。完成条件：检查 `aggregation.json` 与 `design-report.md` 中每章和每节的状态及原因；若至少有一个互动通过本地校验，则存在 `proposed-plan.json`，否则明确报告没有生成方案。

6. **离线校验方案。** 有方案时运行：

       python -m scripts.nlm_course_polish validate <课程地址> --work-root <工作区> --plan <工作目录>/proposed-plan.json

   该命令只检查本地快照和方案，不访问或修改平台。校验失败时修复产物并重新汇总、校验；无法修复时报告具体原因并停止。

7. **按用户要求决定是否写入。** 用户没有明确要求修改或发布课程时，在汇报方案后停止。用户明确要求时，运行：

       python -m scripts.nlm_course_polish run <课程地址> --work-root <工作区> --plan <工作目录>/proposed-plan.json

   该命令使用既有写入和续跑流程。逐目标记录 Studio 结果并回读组件、顺序及发布状态。单节故障后继续处理其他目标；重跑前按检查点与当前 Studio 状态对账，避免重复创建。带 `--plan` 的运行不容忍课程来源缺口。

8. **汇报结果。** 返回整课诊断、汇总方案和聚合状态的路径，说明互动类型及数量、每章讨论数量、被跳过/失败/未分类/来源不可用的章节与原因；若有写入，再报告各目标的 Studio 发布状态和未完成项。除非用户要求查看详情，不输出完整课程快照、报告或方案。不要输出凭据或令牌。

完整的输入与状态契约见[章节工作流](references/chapter-workflow.md)；agent 分工见[交接约定](references/subagent-analysis.md)；互动 JSON 与执行约束见[方案格式](references/analysis-plan.md)。
