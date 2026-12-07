---
name: nlm-course-polish
description: 根据课程地址分析或更新 NLM 课程互动，由子 agent 按原始提示词设计题后互动，保留课程结构和原有小测验。
---

# 课程互动优化

课程分析由独立上下文的子 agent 完成。子 agent 必须完整阅读并执行[互动设计提示词](prompts/course-design.txt)；主 agent 只接收简短结果和产物路径，不加载提示词正文或整份课程快照。只设计课程互动，不读取、设计、统计或修改作业，也不处理习题及考试。

本 skill 的写入范围是在线训战单元的题后互动：替换题后最后一个 discussion，或在题后没有互动时补充。已有非讨论互动且没有目标 discussion 时保留现状；课程满意度调查虽不计入业务互动数量，在这里仍占用既有互动位置。保留课程结构及其他既有组件的内容和相对顺序。设计建议可以超出这个写入范围，但不能把建议当作已执行操作。

1. 在本 skill 目录使用 Python 3.10 或更新版本运行 `python -m scripts.nlm_course_polish locate <HTTPS 课程地址> --work-root <工作区>`。记录完整 course key、tenant、Studio/LMS 地址和工作目录。缺少 `requests` 时安装 `requirements.txt`。认证优先使用 `FIRA_SAAS_OP_COOKIE` 与 `FIRA_SAAS_OP_CSRF_TOKEN`（或 Cookie 内的 `csrftoken`），否则使用 `FIRA_SAAS_OP_ACCOUNT` / `FIRA_SAAS_OP_PASSWORD`。完成条件：课程地址与租户环境均能解析。
2. 按[课程来源采集](references/collect-mcp.md)保存实时课程 MCP 来源，再运行 `python -m scripts.nlm_course_polish run <课程地址> --work-root <工作区>`。脚本读取实时教学内容、Studio 课程结构及既有互动，不获取习题和作业组件内容。完成条件：返回 `analysis_required`，且课程来源与结构核验通过。
3. 调用当前环境的子 agent 创建工具，启动一个负责整课分析的独立子 agent；工具支持时设置 `fork_turns="none"`，不指定模型。只传当前用户的具体要求和以下绝对路径：工作目录中的 `analysis-input.json`，本 skill 的 `prompts/course-design.txt`、`references/analysis-plan.md`、`references/subagent-analysis.md`，以及工作目录。不得在派遣消息中粘贴课程数据或提示词全文。子 agent 按[子 agent 交接要求](references/subagent-analysis.md)完成分析、保存报告和方案，并只返回简短摘要及路径。子 agent 不可用或分析失败时，报告原因并停止，不能改由主 agent 读取课程全文代替。完成条件：子 agent 返回成功、报告与方案文件存在，且方案通过本地校验。
4. 未明确要求修改平台课程时，在完成方案后停止。用户明确要求更新或发布时，使用子 agent 已核验的 `<工作目录>/proposed-plan.json` 运行 `python -m scripts.nlm_course_polish run <课程地址> --work-root <工作区> --plan <工作目录>/proposed-plan.json`。脚本按方案处理目标互动，保存可续跑记录并发布受影响小节；从 Studio 回读结构、互动数据和发布状态，核对组件顺序及 `published` / `has_changes`。对单节故障继续处理其他目标；重跑前核对当前状态，避免重复创建互动。完成条件：每个目标均有 Studio 可核验结果，或有明确的失败、跳过、未确认原因。
5. 根据子 agent 摘要汇报诊断与方案文件、各类互动及每章讨论数量、未达成原则的原因；如有写入，再汇报 Studio 发布结果及未完成项。除用户明确要求查看细节外，不读取或输出完整报告和方案。`analysis-input.json`、`plan.json`、`actions.json` 和 `result.json` 可用于回查。不要输出凭据或令牌。
