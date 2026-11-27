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

从原题中按核心知识覆盖、场景价值、题目质量和重复程度选择，至少有 10 道可用题时选 10 道，不足时全部使用；疑似答案与课程内容冲突的题排除并注明原因。每道原题必须在 `selected` 或 `excluded` 恰好出现一次，不新编题目或答案。脚本从原题快照带入题干、选项、答案、解析与来源，不从方案复制改写的题目。用户选择跳过考试时仍完成互动分析，`exam` 可留空。若课程资料已变化，脚本会要求按新快照重新分析。

`course_analysis.sections` 必须逐一覆盖当前 Studio 中的全部 `sequential`；重要程度使用“重点”“普通”“概述”或“其他”。`facts` 不能空，`inferences` 可以空。每项新增互动的 `basis` 说明课程依据与独立目标。

未选题的 `kind` 为 `answer_conflict`（答案疑似冲突）、`unusable`（题目确不可用）或 `not_selected`（可用但超出十题）；后者仍计入可用题数量，不得借此缩减不足十题的考试。

首张实施票只实现投票；不要把其他类型伪装成投票。后续扩展应在入口和本格式同步增加对应类型及字段。
