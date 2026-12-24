# 课程来源采集与运行环境

## Python 与 Studio 认证

在本 skill 目录使用 Python 3.10 或更新版本。首次运行前安装运行依赖：

    python -m pip install -r requirements.txt

脚本通过 `requests` 使用 HTTPS 读取 Studio 课程结构与既有互动，并在用户明确要求时写入组件。`locate` 的输出提供本次运行的完整课程标识（course key）、租户（tenant）、Studio/LMS 地址及工作目录；后续采集必须沿用这些值。

Studio 认证读取当前进程的环境变量。优先使用 `FIRA_SAAS_OP_COOKIE` 与 `FIRA_SAAS_OP_CSRF_TOKEN`：Cookie 必须包含有效的 Studio 会话，CSRF token 可单独设置，也可从 Cookie 中的 `csrftoken` 读取。设置了 Cookie 时不会回退到账号密码。没有 Cookie 时使用 `FIRA_SAAS_OP_ACCOUNT` 与 `FIRA_SAAS_OP_PASSWORD` 完成登录，并从登录会话获取 CSRF token。不要把凭据放入课程工作目录、派遣消息、日志或汇报中；调用失败时只报告认证错误状态。

## 保存实时课程 MCP 来源

使用 `locate` 返回的 `tenant`、完整 `course_id` 和 `work_dir`。只调用实时课程 MCP 的 `get_lms_base(tenant)` 和 `get_runtime_course_content(tenant, course_id)`，分别将各自的 `structuredContent` 保存为 `mcp-lms-base.json`、`mcp-runtime.json`。每次新运行都重新采集两份来源，不用旧快照替代实时来源。不要调用非实时的 `get_course_structure`，也不要在实时 MCP 请求中启用题目或互动包含选项。

MCP 返回的地址必须是服务实际返回值，不是请求参数的回显。运行脚本会核对实时来源环境、课程标识（course key）、章／节／单元定位及 Studio 当前父级；保留各单元 HTML 与 `imagesgallery` 内容，从 Studio 当前大纲读取组件结构，并从 XBlock API 读取互动配置。习题和作业只保留结构定位，不读取组件内容。不要使用叶子标题或顺序推断组件身份。

在 Codex 中可通过 `functions.exec` 调用两个 MCP 工具，并使用 Node.js 交互式运行环境（REPL）写文件。长结果分块保存，检查每次调用是否失败；不要把课程数据或凭据打印到输出。以下代码中的 `dir`、`tenant`、`courseId` 取自 `locate` 结果，路径作为 JavaScript 字符串传递，不拼接 shell 命令：

```javascript
const calls = [
  ["mcp-lms-base.json", "mcp__insights_mcp_server__get_lms_base", {tenant}],
  ["mcp-runtime.json", "mcp__insights_mcp_server__get_runtime_course_content", {tenant, course_id: courseId}],
];
const results = await Promise.all(calls.map(([, name, args]) => tools[name](args)));
for (let k = 0; k < calls.length; k++) {
  const result = results[k];
  if (result.isError || !result.structuredContent) throw new Error(`MCP 来源不可用: ${calls[k][0]}`);
  const data = JSON.stringify(result.structuredContent);
  let pos = 0;
  while (pos < data.length) {
    let end = Math.min(pos + 12000, data.length);
    const a = data.charCodeAt(end - 1), b = data.charCodeAt(end);
    if (end < data.length && a >= 0xD800 && a <= 0xDBFF && b >= 0xDC00 && b <= 0xDFFF) end--;
    const method = pos === 0 ? "writeFile" : "appendFile";
    const path = `${dir}/${calls[k][0]}`;
    const code = `var fs = await import("node:fs/promises"); await fs.${method}(${JSON.stringify(path)}, ${JSON.stringify(data.slice(pos, end))}, "utf8");`;
    const saved = await tools.mcp__node_repl__js({code, title: "保存课程来源"});
    if (saved.isError) throw new Error(`无法保存 MCP 来源: ${calls[k][0]}`);
    pos = end;
  }
}
```

若任一 MCP 调用失败、缺少 `structuredContent`、来源环境不匹配或结果不能保存，报告缺失并停止；不要用旧快照假装来源新鲜。来源保存成功后运行 `run` 无 `--plan` 生成并核验 `analysis-input.json`，其状态应为 `analysis_required`。只有在本地方案通过 `validate` 后，才按用户明确要求运行 `run --plan`。

## Studio 发布回读

发布校验只读取 Studio：用当前 Studio 大纲核对保存后的组件及顺序，用 Studio 发布大纲核对小节和单元的 `published` / `has_changes` 状态；发布树包含 vertical 子组件列表时，也逐项对比顺序。vertical 发布树省略子组件时，以 Studio 当前树和 `get_block` 回读互动数据核对完整性，并结合发布状态确认无待发布改动。不要请求 LMS 学员端页面或按浏览器渲染结果校验。

## 题后互动替换、串行写入与发布门槛

用户要求更新课程时，先运行本地 `validate` 并确认返回 `valid`，再运行 `run --plan`。`run --plan` 会在创建 Studio 客户端之前再次检查本地快照、方案、`aggregation.json`、逐节状态和来源缺口；之后核对当前课程身份、Studio 结构及实时字幕页序。不要在章节分析批次仍运行时启动写入。

来源缺口不一概阻止部分方案。若快照含 `source_gaps`，方案必须是 `partial`、为所有 Studio 小节提供聚合状态，并且缺口小节没有互动 ID；该节需显式标为可安全跳过/失败的状态，或为正常非目标。可接受的缺口状态为 `skipped`、`failed`、`classification_unavailable`、`ambiguous_enabling_unit`、`ambiguous_training_unit`、`gallery_missing`、`gallery_caption_empty_or_unreadable`、`result_unavailable`、`invalid_plan`、`duplicate_interaction_id`。缺口落在正常非目标小节时也可标为 `overview`、`no_structural_pair`、`excluded_special_chapter` 或 `not_target`。未覆盖的缺口、标为可执行目标的缺口小节、或缺少上述聚合状态时，`validate` 会在 Studio 访问前拒绝方案。缺口对应的其他章节仍可继续处理。

写入只针对目标小节“在线训战”单元最后一道题之后的互动。已有 `poll`、`survey`、`discussion`、`word_cloud`、`debate` 或 `course_satisfaction` 时，逐个删除所有此区域内可确认的互动，再创建本次方案中的互动；若没有互动，则追加一个。题目、题间互动、题后非互动组件、非目标小节和独立满意度调查章保留。类型、边界、顺序或组件内容无法确认时停止该小节，不猜测。

删除前保存逐组件检查点，删除后回读 Studio 大纲并确认该组件已消失，再处理下一个目标。续跑时将检查点与当前结构和原顺序逐项对账；旧版单讨论检查点只有在组件清单、原位置和删除状态均能安全还原时才迁移，状态不明则停止。新互动保存后回读 `get_block` 与当前大纲，确认互动内容和最终组件顺序，再发布对应的 vertical 和 sequential。Studio 读取、删除、创建、配置、排序、发布及其回读均串行执行；失败或未确认的小节不发布，其他独立目标继续处理。具体入口见[工作流](workflow.md#更新与发布)。
