# 课程来源采集

使用 `locate` 返回的 `tenant`、完整 `course_id` 和 `work_dir`。只调用实时课程 MCP 的 `get_lms_base(tenant)` 和 `get_runtime_course_content(tenant, course_id)`，分别将其 `structuredContent` 保存为 `mcp-lms-base.json`、`mcp-runtime.json`。不要调用非实时的 `get_course_structure`；课程结构和既有互动由运行脚本通过 Studio API 实时读取，因此不要在实时 MCP 请求中启用题目或互动包含选项。

MCP 返回的地址必须是服务实际返回值，不是请求参数的回显。运行脚本会核对实时来源环境、course key、章/节/单元定位及 Studio 当前父级；随后从 Studio 当前大纲读取组件结构，并从 XBlock API 读取互动配置。习题只保留结构定位，不读取题干、选项、答案或解析。不要使用叶子标题或顺序推断组件身份。

发布校验不调用非实时结构 MCP：Studio 发布树提供 `published` / `has_changes` 状态；垂直单元的学员端 HTML 从 LMS `GET /xblock/<vertical>` 读取，并按直属 `.vert-N[data-id]` 顺序与 Studio 当前保存态对账。只有明确未发布状态或完整 HTML 明确缺项/顺序不同时重试一次；认证失败、网络错误、超时、空响应或结构不完整本身不会触发重试，但若 Studio 仍明确报告 `published=false` 或 `has_changes=true`，该独立失败信号仍允许唯一一次重试。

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
    const code = `var fs = await import('node:fs/promises'); await fs.${method}(${JSON.stringify(path)}, ${JSON.stringify(data.slice(pos, end))}, 'utf8');`;
    const saved = await tools.mcp__node_repl__js({code, title: "保存课程来源"});
    if (saved.isError) throw new Error(`Cannot save MCP source: ${calls[k][0]}`);
    pos = end;
  }
}
```

若实时 MCP 不可用或结果不能保存，报告具体缺失并停止写入，不用旧快照冒充实时来源。每次新运行都重新采集两份 MCP 来源；课程结构和互动则由脚本再次从 Studio 读取。
