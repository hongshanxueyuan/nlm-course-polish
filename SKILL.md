---
name: nlm-course-polish
description: 根据课程地址和自然语言要求更新 NLM 课程题后互动；保留课程结构、在线训战和原有小测验。
---

# 课程互动扩展

课程改造自动执行。先核对课程身份、实时教学内容和 Studio 保存态，再生成互动方案；只在目标互动可唯一定位且课程环境可核验时写入。

1. 在本 skill 目录使用 Python 3.10 或更新版本运行 `python -m scripts.nlm_course_polish locate <HTTPS 课程地址> --work-root <工作区>`。记录完整 course key、tenant、Studio/LMS 地址和工作目录。缺少 `requests` 时安装 `requirements.txt`。认证优先使用 `FIRA_SAAS_OP_COOKIE` 与 `FIRA_SAAS_OP_CSRF_TOKEN`（或 Cookie 内的 `csrftoken`），否则使用 `FIRA_SAAS_OP_ACCOUNT` / `FIRA_SAAS_OP_PASSWORD`。完成条件：课程地址与租户环境均能解析。
2. 按[课程来源采集](references/collect-mcp.md)调用实时课程 MCP，将实际 LMS 地址和实时教学内容保存到工作目录。随后运行 `python -m scripts.nlm_course_polish run <课程地址> --work-root <工作区>`。脚本从 Studio 当前结构读取课程组件和既有互动；习题正文、选项、答案及解析不属于读取或分析前置条件。完成条件：返回 `analysis_required`，且课程来源与结构核验通过。
3. 阅读工作目录中的 `analysis-input.json`、[运营提示词](prompts/course-design.txt)和[方案格式](references/analysis-plan.md)，根据实时讲解和既有互动设计方案。按课程证据判断各节重要程度和互动目标；题后已有非讨论互动（包括课程满意度调查）且没有目标 discussion 时保留现状，不在该节新增方案。保持课程结构、在线训战和原小测验不变。完成条件：方案只包含课程分析与题后互动，不要求习题选题、考试计分或迁移信息。
4. 运行 `python -m scripts.nlm_course_polish run <课程地址> --work-root <工作区> --plan <方案文件>`。脚本按方案处理目标互动，保存可续跑记录，并通过 Studio 发布受影响的小节。发布后从 Studio 回读小节结构、互动组件数据和发布状态，核对组件顺序、互动内容及 `published` / `has_changes`。对单节故障继续处理其他目标；重跑前核对当前状态，避免重复创建互动。完成条件：每个目标互动、课程结构、发布状态和顺序均有 Studio 可核验结果，或有明确的失败、跳过、未确认原因。
5. 汇报互动类型、数量、顺序、Studio 发布结果、在线训战保留状态及未完成项。`analysis-input.json`、`plan.json`、`actions.json` 和 `result.json` 可用于回查。不要输出凭据或令牌。
