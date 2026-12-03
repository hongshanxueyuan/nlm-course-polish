# 教学分析与互动方案

以运行目录中的 `analysis-input.json` 为唯一课程快照。它包含实时教学讲解、Studio 课程结构、在线训战单元定位和既有互动配置。习题只以组件定位出现在课程结构中；方案不读取或复制题干、选项、答案和解析。

## 分析规则

- 按课程事实分析主线、受众、业务场景、各节目标和重要程度；在 `facts` 与 `inferences` 中区分材料明确内容和审慎推断，不补造制度、流程、权限或数据。
- `course_analysis.sections` 必须覆盖输入中 Studio 的全部 `sequential`，并使用原样 locator。重要程度使用“重点”“普通”“概述”或“其他”。
- 只使用 `analysis-input.json` 中的 `source_fingerprint`、课程内容和组件定位。不要根据标题或顺序猜测组件归属。
- 保留课程章、节、单元、在线训战和原有习题。不要设计习题迁移、考试、计分或评分配置变更。
- 保留训战作业、满意度调查、非目标讨论、非目标互动和“本节要点”的内容及顺序。互动内容必须有课程依据；涉及真实案例时提示学员脱敏。
- 目标位置是在线训战单元中习题之后的互动区域。新互动按方案顺序追加到题后。需要替换最后一个题后 discussion，或题后没有互动需补位时，方案至少提供一个新互动。若题后已有非讨论互动且没有目标 discussion，则保持现状，并且不要在 `interactions` 中为该节输出新互动；题后课程满意度调查也算已有的非讨论互动，但不是本次可创建的业务调查问卷。

## 数量与类型

- 重点节原则上安排两个目标互补的互动；第二个没有独立价值时只安排一个，并说明原因。普通节通常安排一个。
- 讨论、调查问卷、投票、词云和辩论是可选类型。内容适配度和学员输入负担优先于全课类型覆盖。
- 调查问卷使用三档或五档评分量表。讨论和辩论应少而精；只有课程内容能支撑真实取舍时才设计辩论。不得把制度红线或明确审批要求写成可辩论事项。
- 同一节的多个互动承担不同目标，不重复收集同类信息。提问应聚焦一个真实场景和具体产出，避免要求长篇复盘。

## 方案格式

以 UTF-8 保存 JSON。每个互动必须有稳定 `id`、课程原样 `section` 与 `vertical` locator、`type`、`title` 和说明课程依据及独立目标的 `basis`。

```json
{
  "source_fingerprint": "从 analysis-input.json 原样复制",
  "course_analysis": {
    "facts": ["课程明确提供的事实"],
    "inferences": ["根据内容作出的审慎推断"],
    "sections": [
      {
        "section": "Studio sequential locator",
        "goal": "本节目标",
        "importance": "重点",
        "basis": "课程内容与目标提供的判断依据"
      }
    ]
  },
  "interactions": [
    {
      "id": "稳定的互动标识",
      "section": "Studio sequential locator",
      "vertical": "Studio 在线训战 vertical locator",
      "type": "voting",
      "title": "互动名称",
      "question": "完整问题；涉及真实案例时提醒脱敏",
      "answers": ["选项一", "选项二"],
      "min_selections": 1,
      "max_selections": 1,
      "basis": "课程依据及该互动的独立目标"
    }
  ]
}
```

互动类型与必需字段：

- `voting`：`question`、`answers`、`min_selections`、`max_selections`。
- `survey`：`prompt`、`questions`、`answers`；`answers` 为三档或五档评分文本。
- `discussion`：完整的 `question`，可选 `discussion_category`、`discussion_target`。
- `word_cloud`：`instructions` 和 1–3 的整数 `num_inputs`。
- `debate`：`scenario`、`boundary`、`positive_title`、`positive_description`、`negative_title`、`negative_description`。双方都要有现实依据。

`facts` 必须非空，`inferences` 可以为空。每个 `section` 必须有非空 `goal`、`basis` 和上述重要程度。新互动的 `basis` 要说明课程证据和它独立承担的教学或反馈目标。

## 续跑

重跑前先读取工作目录中的 `plan.json`，沿用互动标识和方案，再用当前 Studio 状态与 `actions.json` 对账。不要仅凭同名判定组件属于本次运行。课程教学内容变化或已完成互动被其他人修改时，保留现状并报告异常。
