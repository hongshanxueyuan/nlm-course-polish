# 课程来源采集

使用 `locate` 返回的 `tenant`、完整 `course_id` 和 `work_dir`。调用现有课程 MCP 的 `get_lms_base(tenant)`、`get_runtime_course_content(tenant, course_id)`、`get_course_structure(tenant, course_id, as_file=false)`，分别将其 `structuredContent` 保存为 `mcp-lms-base.json`、`mcp-runtime.json`、`mcp-structure.json`。当前用户明确要求直接使用实时工具。记录的地址是 MCP 实际返回值，而不是请求参数的回显；脚本还会核对非实时来源地址、course key、实时容器和 Studio 当前结构。不要使用叶子标题或顺序推断叶子组件身份。

在 Codex 中可通过 `functions.exec` 调用三个 MCP 工具并用 Node REPL 写文件。长结果分块保存，检查每次调用是否失败；不要把课程数据或凭据打印到输出。以下代码中的 `dir`、`tenant`、`courseId` 取自 `locate` 结果，路径作为 JavaScript 字符串传递，不拼接 shell 命令：

```javascript
const calls = [
  ["mcp-lms-base.json", "mcp__insights_mcp_server__get_lms_base", {tenant}],
  ["mcp-runtime.json", "mcp__insights_mcp_server__get_runtime_course_content", {tenant, course_id: courseId}],
  ["mcp-structure.json", "mcp__insights_mcp_server__get_course_structure", {tenant, course_id: courseId, as_file: false}],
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

如果当前宿主没有这些 MCP 工具或无法保存结果，报告具体缺失并停止写入，不用 Studio 或旧快照冒充实时来源。每次新运行和等待后重试都重新采集；非实时结果可能尚未同步，脚本以当前 Studio 原题补全并记录差异。
