# 课程来源采集与运行环境

## Python 与 Studio 认证

在本 skill 目录使用 Python 3.10 或更新版本。首次运行前安装运行依赖：

    python -m pip install -r requirements.txt

脚本通过 `requests` 使用 HTTPS 读取 Studio 课程结构与既有互动，并在用户明确要求时写入组件。`locate` 的输出提供本次运行的完整 course key、tenant、Studio/LMS 地址及工作目录；后续采集必须沿用这些值。

Studio 认证读取当前进程的环境变量。优先使用 `FIRA_SAAS_OP_COOKIE` 与 `FIRA_SAAS_OP_CSRF_TOKEN`：Cookie 必须包含有效的 Studio 会话，CSRF token 可单独设置，也可从 Cookie 中的 `csrftoken` 读取。设置了 Cookie 时不会回退到账号密码。没有 Cookie 时使用 `FIRA_SAAS_OP_ACCOUNT` 与 `FIRA_SAAS_OP_PASSWORD` 完成登录，并从登录会话获取 CSRF token。不要把凭据放入课程工作目录、派遣消息、日志或汇报中；调用失败时只报告认证错误状态。

## 保存实时课程 MCP 来源

使用 `locate` 返回的 `tenant`、完整 `course_id` 和 `work_dir`。只调用实时课程 MCP 的 `get_lms_base(tenant)` 和 `get_runtime_course_content(tenant, course_id)`，分别将各自的 `structuredContent` 保存为 `mcp-lms-base.json`、`mcp-runtime.json`。每次新运行都重新采集两份来源，不用旧快照替代实时来源。不要调用非实时的 `get_course_structure`，也不要在实时 MCP 请求中启用题目或互动包含选项。

MCP 返回的地址必须是服务实际返回值，不是请求参数的回显。运行脚本会核对实时来源环境、course key、章/节/单元定位及 Studio 当前父级；保留各单元 HTML 与 `imagesgallery` 内容，从 Studio 当前大纲读取组件结构，并从 XBlock API 读取互动配置。习题和作业只保留结构定位，不读取组件内容。不要使用叶子标题或顺序推断组件身份。

在 Codex 中可通过 `functions.exec` 调用两个 MCP 工具，并用 Node REPL 写文件。长结果分块保存，检查每次调用是否失败；不要把课程数据或凭据打印到输出。以下代码中的 `dir`、`tenant`、`courseId` 取自 `locate` 结果，路径作为 JavaScript 字符串传递，不拼接 shell 命令：

```javascript
const calls = [
  ["mcp-lms-base.json", "mcp__insights_mcp_server__get_lms_base", {tenant}],
  ["mcp-runtime.json", "mcp__insights_mcp_server__get_runtime_course_content", {tenant, course_id: courseId}],
];
const results = await Promise.all(calls.map(([, name, args]) => tools[name](args)));
for (let k = 0; k < calls.length; k++) {
  const result = results[k];
  if (result.isError || !result.structuredContent) throw new Error(`MCP source unavailable: ${calls[k][0]}`);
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
    if (saved.isError) throw new Error(`Cannot save MCP source: ${calls[k][0]}`);
    pos = end;
  }
}
```

若任一 MCP 调用失败、缺少 `structuredContent`、来源环境不匹配或结果不能保存，报告缺失并停止；不要用旧快照假装来源新鲜。来源保存成功后运行 `run` 无 `--plan` 生成并核验 `analysis-input.json`，其状态应为 `analysis_required`。只有在本地方案通过 `validate` 后，才按用户明确要求运行 `run --plan`。

## Studio 发布回读

发布校验只读取 Studio：用当前 Studio 大纲核对保存后的组件及顺序，用 Studio 发布大纲核对小节和单元的 `published` / `has_changes` 状态；发布树包含 vertical 子组件列表时，也逐项对比顺序。vertical 发布树省略子组件时，以 Studio 当前树和 `get_block` 回读互动数据核对完整性，并结合发布状态确认无待发布改动。不要请求 LMS 学员端页面或按浏览器渲染结果校验。

来源缺口容忍仅适用于 `run` 无 `--plan` 的分析快照采集。使用 `run --plan` 执行写入时，课程来源缺口会导致安全校验失败；应重新获取并核对当前来源后再处理。
