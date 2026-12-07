---
name: nlm-course-polish
description: 根据课程地址分析或更新 NLM 课程互动，按原始提示词设计题后互动；保留课程结构、现有训战作业和小测验。
---

# 课程互动优化

每次生成方案都必须完整阅读并执行[原始互动设计提示词](prompts/course-design.txt)。提示词仅移除了习题筛选、迁移和通关考试要求；互动原则、组件文案和训战作业设计保留原始口径。习题正文、选项、答案和解析不属于本次输入，也不修改原小测验。

本 skill 的写入范围是在线训战单元的题后互动：替换题后最后一个 discussion，或在题后没有互动时补充。已有非讨论互动且没有目标 discussion 时保留现状；课程满意度调查虽不计入业务互动数量，在这里仍占用既有互动位置。保留章、节、单元、训战作业、其他互动及其顺序。设计建议可以超出这个写入范围，但不能把建议当作已执行操作。

1. 在本 skill 目录使用 Python 3.10 或更新版本运行 `python -m scripts.nlm_course_polish locate <HTTPS 课程地址> --work-root <工作区>`。记录完整 course key、tenant、Studio/LMS 地址和工作目录。缺少 `requests` 时安装 `requirements.txt`。认证优先使用 `FIRA_SAAS_OP_COOKIE` 与 `FIRA_SAAS_OP_CSRF_TOKEN`（或 Cookie 内的 `csrftoken`），否则使用 `FIRA_SAAS_OP_ACCOUNT` / `FIRA_SAAS_OP_PASSWORD`。完成条件：课程地址与租户环境均能解析。
2. 按[课程来源采集](references/collect-mcp.md)保存实时课程 MCP 来源，再运行 `python -m scripts.nlm_course_polish run <课程地址> --work-root <工作区>`。脚本读取实时教学内容、Studio 课程结构及既有互动，不读取习题内容。完成条件：返回 `analysis_required`，且课程来源与结构核验通过。
3. 完整阅读工作目录中的 `analysis-input.json`、[原始互动设计提示词](prompts/course-design.txt)和[方案格式](references/analysis-plan.md)，先按原提示词完成整课诊断、逐章逐节设计、现有组件处理建议、训战作业建议和数量质量检查，再形成题后可执行方案。核对每章已有及拟新增讨论的最终数量；现有组件或可写位置使原原则无法达成时，记录实际情况与原因，不擅改受保护的组件。完成条件：`design-report.md` 覆盖原提示词的输出要求，方案 JSON 只包含实际可写的题后互动。
4. 未明确要求修改平台课程时，在完成方案后停止。用户明确要求更新或发布时，先确认每个目标位置位于本节全部教学内容之后；无法确认或不满足的节不写入，并报告原因。然后运行 `python -m scripts.nlm_course_polish run <课程地址> --work-root <工作区> --plan <方案文件>`。脚本按方案处理目标互动，保存可续跑记录并发布受影响小节；从 Studio 回读结构、互动数据和发布状态，核对组件顺序及 `published` / `has_changes`。对单节故障继续处理其他目标；重跑前核对当前状态，避免重复创建互动。完成条件：每个目标均有 Studio 可核验结果，或有明确的失败、跳过、未确认原因。
5. 汇报诊断和方案文件、各类互动及每章讨论数量、未达成原则的原因；如有写入，再汇报 Studio 发布结果及未完成项。训战作业的设计只作建议，已有作业不因数量要求被自动修改。`analysis-input.json`、`plan.json`、`actions.json` 和 `result.json` 可用于回查。不要输出凭据或令牌。
