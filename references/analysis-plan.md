# 教学分析与方案格式

完整读取 `analysis-input.json` 中的实时课程讲解、Studio 结构、保留组件清单和原题。根据 [运营原提示词](../prompts/course-design.txt)分析课程主线、受众、场景、各章目标、各节重要程度、现有互动与学员输入负担。明确区分课程事实和推断；不补造企业制度、流程、权限或数据。已保留互动计入数量，待删除的“在线训战”内容不计入最终保留数量。重点节原则上有两个作用互补的互动，普通节通常一个，没有独立目标的概述节可以不设；既有讨论和作业即使超过建议数量也保留。

资料较大时按 `sequential` 定位分块读取讲解、对应单元的既有组件及原题，并在汇总前核对每个节和题目都已分析。原始 MCP 内容和带 XML 的题目快照保存在同一工作目录；分析输入保留题干、选项、答案和解析，不重复展开原始 XML。

以 UTF-8 保存 JSON，顶层格式如下。每个互动的 `section` 是 Studio `sequential` 定位，`vertical` 是该节唯一“赋能内容”定位；不能根据实时叶子标题或顺序猜测组件定位。`id` 是稳定的方案标识，续跑时沿用既有计划中的标识。题干、选项和范围必须完整，真实案例提示脱敏。

```json
{
  "source_fingerprint": "从 analysis-input.json 原样复制",
  "course_analysis": {
    "facts": ["课程明确提供的事实"],
    "inferences": ["根据内容作出的审慎推断"],
    "sections": [
      {"section": "block-v1:...+type@sequential+block@...", "goal": "本节目标",
       "importance": "重点", "basis": "判断依据"}
    ]
  },
  "interactions": [
    {
      "id": "稳定的互动标识",
      "section": "block-v1:...+type@sequential+block@...",
      "vertical": "block-v1:...+type@vertical+block@...",
      "type": "voting",
      "title": "投票名称",
      "question": "完整问题，涉及真实案例时提示脱敏",
      "answers": ["选项一", "选项二"],
      "min_selections": 1,
      "max_selections": 1,
      "basis": "课程依据及该互动的独立教学目标"
    }
  ],
  "exam": {
    "selected": ["analysis-input.json 中的原题 id"],
    "excluded": [{"id": "未选原题 id", "kind": "not_selected", "reason": "未选原因"}]
  }
}
```

互动项除上述 `voting` 外，还可使用以下类型。每项均须有稳定 `id`、`section`、`vertical`、`title` 和说明课程依据及独立目标的 `basis`：

- `survey`：`prompt` 为完整总题干，`questions` 为调研项文本数组，`answers` 为三档或五档量表文本数组。脚本把标题与总题干一起存入学员可见的显示名。
- `discussion`：`question` 为完整提问和作答要求；可选 `discussion_category`、`discussion_target`。脚本把标题与完整提问一起存入学员可见的显示名。
- `word_cloud`：`instructions` 为完整提示和示例，`num_inputs` 为 1–3 的整数。
- `debate`：`scenario`、`boundary`、`positive_title`、`positive_description`、`negative_title`、`negative_description` 均为非空文本。情境与讨论边界一起写入学员可见的辩题。

每个教学章按原提示词安排讨论，已有且将保留的讨论计入；已有数量超过建议时保留原状。重点节原则上两个互补互动，普通节通常一个；概述节可不设。不要为凑数添加没有课程依据的互动。

从原题中按核心知识覆盖、场景价值、题目质量和重复程度选择，至少有 10 道可用题时选 10 道，不足时全部使用；疑似答案与课程内容冲突的题排除并注明原因。每道原题必须在 `selected` 或 `excluded` 恰好出现一次，不新编题目或答案。脚本从原题快照带入题干、选项、答案、解析与来源，不从方案复制改写的题目。用户选择跳过考试时仍完成互动分析，`exam` 可留空。若原有课程资料已变化，脚本会要求按新快照重新分析；本 skill 自己创建、排序和发布的组件不使已保存方案失效。

`course_analysis.sections` 必须逐一覆盖当前 Studio 中的全部 `sequential`；重要程度使用“重点”“普通”“概述”或“其他”。`facts` 不能空，`inferences` 可以空。每项新增互动的 `basis` 说明课程依据与独立目标。

未选题的 `kind` 为 `answer_conflict`（答案疑似冲突）、`unusable`（题目确不可用）或 `not_selected`（可用但超出十题）；后者仍计入可用题数量，不得借此缩减不足十题的考试。

续跑时先读取工作目录中的 `plan.json`，沿用其中 `analysis` 的互动标识与方案，并以当前 Studio 状态和 `actions.json` 对账；不因同名认定已有组件是本次创建。课程原有资料变化或已完成互动被其他人修改时，保留并报告对应异常。

考试迁移还依靠不可覆盖的 `migration-snapshot.json` 和 `exam-actions.json`：部分原单元已删除时，从快照恢复完整原题和选题，并核对仍存在的原题。原组件含多道题而只选其中一部分时，无法证明无损分离则停止考试迁移并保留原单元。课程评分权重保持原样；新考试逐一核对答题字段和组件权重，确保每题 1 分。
