# 章节结果与方案格式

本文件规定 `chapter-result.json` 中的互动对象，以及课程写入器使用的聚合方案字段。章节输入、归属规则、覆盖状态和聚合行为以 `chapter-workflow.md` 为准。题后替换、删除检查点、串行写入和发布门槛以 `SKILL.md` 第 7 步为准；来源刷新和 Studio 回读见 `collect-mcp.md`。整课预分析的格式与教学原则见 `course-preanalysis.txt`；逐章互动设计原则见 `chapter-interaction-design.txt`。

章节智能体只写入 `chapter-result.json`，不写 `proposed-plan.json`，不访问 Studio，也不发布课程更改。`aggregate` 负责生成整课方案，并依据本地来源快照校验收集到的互动对象。

## 章节结果结构

使用 UTF-8 编码，将 JSON 保存到 `chapter-jobs.json` 为本章指定的结果路径。课程指纹和章节输入指纹必须原样回显。按章节包顺序覆盖其中每个小节，且每个小节恰好出现一次。结果中不得包含其他章节的互动。

```json
{
  "chapter": "chapter-input.json 中的 Studio 章节定位符",
  "source_fingerprint": "原样回显的课程来源指纹",
  "input_fingerprint": "原样回显的章节输入指纹",
  "status": "complete",
  "sections": [
    {
      "section": "Studio 小节定位符",
      "status": "designed",
      "interaction_ids": ["稳定且全课程唯一的互动标识"]
    }
  ],
  "interactions": [
    {
      "id": "稳定且全课程唯一的互动标识",
      "section": "Studio 小节定位符",
      "vertical": "该小节对应的在线训战单元定位符",
      "type": "voting",
      "title": "【投一投】互动主题",
      "question": "本节介绍了识别关键困难的方法。结合实际情境，选择当前最需要优先处理的困难（最多选择 2 项）。",
      "answers": ["困难名称：具体场景说明。", "另一困难：具体场景说明。"],
      "min_selections": 1,
      "max_selections": 2,
      "basis": "本章字幕依据及该互动的独立目标"
    }
  ]
}
```

每个互动 ID 必须非空，且在全课程范围内唯一。`section` 和 `vertical` 必须使用章节包中的原始定位符；`vertical` 必须是该小节已确认的在线训战单元。每个 `designed` 小节必须引用且只引用一个互动 ID；`interactions` 中的对象也必须与这些引用一一对应。每个可生成目标小节至多配置一个互动。

使用确定性 ID 格式 `interaction:{chapter.locator}:{section.locator}`，并替换为本章节包中的原始定位符。该格式可在章节智能体无法读取其他章节结果的情况下，仍保证互动归属明确且全课程唯一。

每个互动对象的 `id`、`section`、`vertical`、`type`、`title` 和 `basis` 必须非空。`basis` 同时说明课程依据和该互动的独立学习目标。支持的组件类型及字段如下：

- `survey`：字段为 `title`、`prompt`、`questions` 和 `answers`。`title` 包含完整的【小调查】标签及主题；`prompt` 只写填写说明和量表两端解释，不重复标题或标签，因为 Studio 会将二者拼接显示为 `title：prompt`。`questions` 写具体调研项；所有调研项共用的 `answers` 必须为 `["1", "2", "3", "4", "5"]` 或 `["1", "3", "5"]`。
- `voting`：字段为 `question`、`answers`、`min_selections` 和 `max_selections`。`title` 放置【投一投】标签；`question` 不重复该标签，并包含简短的知识点导入、问题和单选／多选上限。每个选项采用“选项名称：具体场景说明”的格式。
- `discussion`：必填字段为 `question`，可选字段为 `discussion_category` 和 `discussion_target`。`title` 以【讨论广场】开头。`question` 用一个简短段落写出知识点导入、任务和轻量同伴互动。
- `word_cloud`：字段为 `instructions` 和整数 `num_inputs`，取值为 1 至 3。`title` 以【小调查】开头；`instructions` 包含简短示例和要求提交的词数。
- `debate`：字段为 `scenario`、`boundary`、`positive_title`、`positive_description`、`negative_title` 和 `negative_description`。`title` 以【辩一辩】开头。

组件文案、受众适配、来源限制、互动配额及章节结果状态以 `chapter-interaction-design.txt` 和 `chapter-workflow.md` 为准。互动不能设计成知识测验，也不能为非目标小节添加互动。

## 聚合方案

所有章节结果通过校验后，`aggregate` 会在至少有一个互动通过本地校验时生成 `proposed-plan.json`。方案保留原始 `source_fingerprint`，覆盖 Studio 中的全部小节，并且只包含已接纳的互动。方案还记录协调方归属、聚合状态和逐节结果，供审核。

聚合方案还包含 `caption_fingerprint`，即对每个实时 `imagesgallery` 内容块的 vertical 定位符、原始列表序号和未修改字幕文本计算的摘要。本地 `validate` 和 `run --plan` 会将其与当前实时来源比对。因此，即使旧版 `source_fingerprint` 未变化，字幕页序改变也会使新生成的方案失效。不包含此字段的旧版方案仍兼容原有字幕摘要校验。

方案中的 `course_analysis` 来自 `preanalysis.json`，包含 `facts`、`inferences`、受众和章节背景，以及所有小节原始定位符、目标、依据和 `kind`。若预分析明确提供了有效的 `importance`，应予保留；只有缺少 `importance` 时，才从 `kind` 映射旧版方案值：`body` → `普通`、`overview` → `概述`、`unknown` → `其他`。小节记录中须继续保留 `kind`。

`section_statuses` 记录章节和小节定位符、结果状态、互动 ID 及原因。缺失、过期、失败、无效、ID 重复、未分类或来源不可用的结果，都不能解释为无需设计互动。通过校验的部分章节互动可以保留在 `partial` 方案中。如果没有任何互动通过校验，就不生成 `proposed-plan.json`；应从 `aggregation.json` 和 `design-report.md` 查看原因。

不要手动合并章节结果。修正章节产物后，重新运行 `aggregate`，再使用 `validate` 校验 `proposed-plan.json`。`validate` 只本地检查来源快照、方案、聚合摘要、小节覆盖情况和来源缺口规则，不访问 Studio。只有用户要求更新课程且 `validate` 返回 `valid` 后，才运行 `run --plan`。该命令会在连接 Studio 前重复本地预检，随后核对当前课程和实时来源，包括存在时的字幕摘要。协调方方案必须为每个 Studio 小节提供状态；存在来源缺口时，仅可在 `chapter-workflow.md` 规定的部分方案条件下写入。

执行更新时，移除目标在线训战单元最后一道题之后所有可确认的互动（包括 `course_satisfaction`），再安装方案中的单个互动；如果该处原本没有互动，则追加新互动。写入器会逐个记录并回读删除结果后再继续，保留题目和其他组件的原有相对顺序；无法确认旧状态时停止。新互动及最终顺序均须创建并回读确认后才能发布。Studio 的读取、写入和发布按顺序执行；失败或未确认的小节不发布，其他独立小节继续处理。权威检查点与恢复流程见 `SKILL.md` 第 7 步和 `collect-mcp.md`。不含 `caption_fingerprint` 的旧版方案仍兼容原有字幕摘要校验。
