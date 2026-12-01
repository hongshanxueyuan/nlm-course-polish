---
name: nlm-course-polish
description: 根据课程地址和自然语言要求扩展 NLM 课程互动、迁移通关考试并发布；保留原有作业、满意度调查和非在线训战互动。
---

# 课程互动扩展

正常改造自动执行。先取得课程地址，之后以 Studio 当前保存态为写入依据，完成整课分析后才创建互动。课程、租户、权限或数据无法核验时停止受影响的写入并报告原因。

1. 在本 skill 目录使用 Python 3.10 或更新版本运行 `python -m scripts.nlm_course_polish locate <HTTPS 课程地址> --work-root <工作区>`，记录返回的完整 course key、tenant、Studio/LMS 地址和工作目录。没有 `requests` 时安装 `requirements.txt`；不需要现成课程做课目录或其他 skill。认证优先使用 `FIRA_SAAS_OP_COOKIE` 与对应的 `FIRA_SAAS_OP_CSRF_TOKEN`（或 Cookie 内的 `csrftoken`），否则使用 `FIRA_SAAS_OP_ACCOUNT` / `FIRA_SAAS_OP_PASSWORD`；固定 Cookie 失效时需更新它。完成条件：地址和环境均能解析。
2. 按 [课程来源采集](references/collect-mcp.md) 调用实时课程 MCP，只保存实际 LMS 地址与实时结构、讲解。随后运行 `python -m scripts.nlm_course_polish run <课程地址> --work-root <工作区>`。脚本从 Studio 当前大纲读取结构，并通过 Studio XBlock API 读取原题和互动配置，按组件定位与父级对账；不调用非实时课程结构 MCP。完成条件：返回 `analysis_required`；认证、权限、网络或租户错误各自报告。
3. 若返回 `needs_question_decision`，先告知“无法获取原课程的习题组件内容”及具体原因；若确认课程没有习题，也说明不会创建考试。询问继续还是等待。用户选择继续后以 `--decision continue` 重新运行：未读全或存在性不明时跳过考试并保留原“在线训战”；确认没有原题时不创建考试，保存快照后按结果处理原单元。用户选择等待后以 `--decision wait` 重新运行：在返回的 `retry_at` 前不写课程；之后重新采集两份 MCP 来源，并通过 Studio API 重新读取题目及互动。仍读不全则再次说明并询问。约一小时是默认重试间隔，不表示数据会在该时点更新。完成条件：获得继续选择，或重新核对后原题完整。
4. 阅读工作目录的 `analysis-input.json`、[运营原提示词](prompts/course-design.txt)和[方案格式](references/analysis-plan.md)，完整分析课程并生成方案文件。原文后面的反馈示例不是提示词；原文中改写、合并或删除既有互动及调整作业的建议不授权执行。按课程事实及审慎推断设计互动，保留“在线训战”之外的既有互动、作业和满意度调查；将现有保留互动计入数量，并对真实案例提示脱敏。完成条件：整课分析、互动方案、原题选题和排除原因都已保存且与当前快照一致。
5. 运行 `python -m scripts.nlm_course_polish run <课程地址> --work-root <工作区> --plan <方案文件>`。脚本先保存 Studio 当前原题、选题、课程结构和评分配置；在唯一总结章与已有“通关考试”评分类别均可确认时创建考试，回读原题内容及每题 1 分后才删除原“在线训战”。考试或删除结果无法确认时保留受影响原单元；筛选后没有可用题时不建空考试。按方案处理五类互动和唯一“本节要点”，首轮后集中重试可确认的失败项，再发布目标单元。发布树用于核对 `published` 与 `has_changes`；垂直单元的直属组件及顺序从 LMS `GET /xblock/<vertical>` 返回的学员端 HTML 中解析 `.vert-N[data-id]` 核对，考试节的子项在 Studio 发布树提供时一并核对。续跑时只有发布标记和学员端组件顺序均已匹配才跳过发布；仅当 Studio 明确显示未发布/有改动，或完整可解析的 HTML 明确缺少组件/顺序错误时才重试一次。认证、网络、超时、空或不完整回读本身不会触发重试；若 Studio 仍明确显示 `published=false` 或 `has_changes=true`，这一独立失败信号允许唯一一次重试。目标单元已有的其他未发布改动也会随之发布。续跑重新采集 MCP，并可将工作目录的 `plan.json` 直接作为 `--plan`；结合原题快照、操作记录和 Studio 当前状态确认已有结果。完成条件：考试、原单元、每个目标互动、要点和发布均有可核验结果或明确的失败、跳过、未确认原因。
6. 使用目标 LMS 课程地址进入学员端，按已回读的节和单元定位核对新增互动、要点、考试题面及旧单元是否呈现；无法访问或无法确认的部分标为未确认。汇报考试选题、排除原因、实际题数、分值和评分类别，以及原单元删除情况、互动、要点顺序、发布状态和未确认项；`result.json`、`plan.json`、`source-questions.json`、`migration-snapshot.json`、`actions.json` 和 `exam-actions.json` 可用于回查。不要输出凭据或令牌。
