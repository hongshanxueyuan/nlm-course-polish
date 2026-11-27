---
name: nlm-course-polish
description: 根据课程地址和自然语言要求，读取课程讲解与原习题，设计并发布课程互动，保留其他既有课程内容。
---

# 课程互动扩展

正常改造自动执行。先取得课程地址，之后以 Studio 当前保存态为写入依据，完成整课分析后才创建互动。课程、租户、权限或数据无法核验时停止受影响的写入并报告原因。

1. 在本 skill 目录使用 Python 3.10 或更新版本运行 `python -m scripts.nlm_course_polish locate <课程地址> --work-root <工作区>`，记录返回的完整 course key、tenant、Studio/LMS 地址和工作目录。没有 `requests` 时安装 `requirements.txt`；不需要现成课程做课目录或其他 skill。认证优先使用 `FIRA_SAAS_OP_COOKIE` 与对应的 `FIRA_SAAS_OP_CSRF_TOKEN`（或 Cookie 内的 `csrftoken`），否则使用 `FIRA_SAAS_OP_ACCOUNT` / `FIRA_SAAS_OP_PASSWORD`；固定 Cookie 失效时需更新它。完成条件：地址和环境均能解析。
2. 按 [课程来源采集](references/collect-mcp.md) 调用现有课程 MCP，保存实际 LMS 地址、实时讲解和非实时课程结构。随后运行 `python -m scripts.nlm_course_polish run <课程地址> --work-root <工作区>`。脚本读取 Studio 当前结构和原题，按组件定位与父级对账，并把完整来源与原题快照写入课程工作目录。完成条件：返回 `analysis_required`；认证、权限、网络或租户错误各自报告，不当成同步延迟。
3. 若返回 `needs_question_decision`，先告知“无法获取原课程的习题组件内容”；若确认课程没有习题，也说明不会创建考试。询问继续还是等待。用户选择继续后以 `--decision continue` 重新运行：未读全或存在性不明时跳过考试并保留原“在线训战”。用户选择等待后以 `--decision wait` 重新运行：在返回的 `retry_at` 前不写课程，约一小时后重新采集三份 MCP 来源再运行；仍读不全则再次说明并询问。约一小时是经验刷新节点，不是同步保证。完成条件：获得继续选择，或重新核对后原题完整。
4. 阅读工作目录的 `analysis-input.json`、[运营原提示词](prompts/course-design.txt)和[方案格式](references/analysis-plan.md)，完整分析课程并生成方案文件。原文后面的反馈示例不是提示词；原文中改写、合并或删除既有互动及调整作业的建议不授权执行。按课程事实及审慎推断设计互动，保留“在线训战”之外的既有互动、作业和满意度调查；将现有保留互动计入数量，并对真实案例提示脱敏。完成条件：整课分析、互动方案、原题选题和排除原因都已保存且与当前快照一致。
5. 运行 `python -m scripts.nlm_course_polish run <课程地址> --work-root <工作区> --plan <方案文件>`。脚本再次核对来源并保存计划，按方案创建、配置和回读五类互动，基于完整子组件列表移动唯一“本节要点”；先处理所有目标，再集中重试失败项，最后发布并回读目标单元，包括仍有失败项的单元。目标单元已有的其他未发布改动也会随之发布。请求结果不确定时先回读，不能唯一确认时保留未确认状态。续跑重新采集 MCP 后可将工作目录的 `plan.json` 直接作为 `--plan`，沿用操作记录并核对当前状态。完成条件：每个计划目标都有保存、排序和发布的结果或明确的失败、跳过、未确认原因。
6. 汇报课程、互动、选题与排除原因、要点顺序、发布状态和未确认项；工作目录的 `result.json`、`plan.json`、`source-questions.json` 与 `actions.json` 可用于回查。学员端未能验证时标为未确认。不要输出凭据或令牌。

此版本支持五类互动；考试创建和原单元删除由后续实施票扩展，未实现的步骤不得报告为已完成。
