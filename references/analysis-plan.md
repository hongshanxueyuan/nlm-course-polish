# 教学分析与互动方案

`analysis-input.json` 汇集实时教学内容、Studio 课程结构和既有互动。先完整执行[原始互动设计提示词](../prompts/course-design.txt)，再按本文件映射为可执行 JSON；本文件不替代提示词的教学原则和文案要求。习题只作为结构定位，不读取、筛选、移动或改写。

## 设计报告

保存 `design-report.md`，覆盖原提示词的课程诊断、逐章逐节互动设计、现有组件处理清单、训战作业及数量与质量检查。对每节说明内容类型、重要程度及依据、建议互动的完整文案和位置、互动数量和互补关系。概述节不设互动或重点节只设一个时说明理由。

统计每章已有和拟新增的讨论，考虑目标 discussion 被替换后的数量：每个教学章应有一道讨论，保留的既有讨论计入，不以辩论或满意度调查代替。若已有受保护的讨论过多，或没有可写位置导致不足，列出实际数量、限制和建议，不宣称达标。同一节已有非讨论互动且没有目标 discussion 时，保留现状；仍在报告中给出适用的设计判断，不在可执行列表中新增该节互动。满意度调查单独统计，不计入业务互动数量。

现有互动的改写、合并或删除建议与实际可执行操作分开标注。盘点并保留现有训战作业；按原提示词给出设计或保留的唯一作业文案、完成方式和脱敏要求。若既有作业超过一个或内容无法核验，报告差异，不自动增删或修改作业。对照 Studio 结构检查各节教学内容是否缺失；内容、组件数据或顺序缺失时说明缺口，不补造，也不写入无法确认依据或位置的互动。

## 可执行方案

以 UTF-8 保存方案 JSON。`source_fingerprint` 从 `analysis-input.json` 原样复制，`course_analysis.sections` 覆盖 Studio 的全部 `sequential`；使用输入中的 locator，不根据标题或顺序猜测组件归属。

`interactions` 只放本次可实际写入的题后互动：目标位置有 discussion 时替换最后一个，题后没有互动时补位；保留的既有互动和仅供参考的建议不放入列表。每个目标必须属于其所在节唯一的在线训战单元，并位于该节全部教学内容之后。位置不能核验或不满足时不写入该节，报告具体原因。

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
      "title": "【投一投】互动主题",
      "question": "【投一投】根据实际经验选择最常见的困难（最多选择2项）",
      "answers": ["A. 困难名称：具体场景说明。", "B. 困难名称：具体场景说明。"],
      "min_selections": 1,
      "max_selections": 2,
      "basis": "课程依据及该互动的独立目标"
    }
  ]
}
```

`facts` 必须非空，`inferences` 可以为空。每节的 `goal`、`basis` 必须非空，`importance` 使用“重点”“普通”“概述”或“其他”。每个互动必须有稳定 `id`、`section`、`vertical`、`type`、`title` 和说明课程依据及独立目标的 `basis`。

互动类型与字段：

- `survey`：`title` 和 `prompt` 使用相同的完整【小调查】标题及两个极端分数说明；`questions` 为多个具体调研项，`answers` 为所有调研项共用的 `["1", "2", "3", "4", "5"]` 或 `["1", "3", "5"]`。
- `voting`：`question` 同一行包含【投一投】、题干和单选或多选上限；`answers` 按原提示词的“选项名称：具体场景说明”编写，`min_selections`、`max_selections` 与文案一致。
- `discussion`：`title` 使用【分享广场】加讨论主题，`question` 是任务与作答要求合成的简洁段落；可选 `discussion_category`、`discussion_target`。
- `word_cloud`：`title` 使用【小调查】加聚焦问题，`instructions` 包含简短示例及提交词数，`num_inputs` 是 1–3 的整数。
- `debate`：`title` 使用【辩一辩】加主题，填写 `scenario`、`boundary`、`positive_title`、`positive_description`、`negative_title`、`negative_description`；背景和双方论点遵循原提示词。

## 续跑

重跑前读取工作目录中的 `plan.json`，沿用互动标识和方案，再用当前 Studio 状态与 `actions.json` 对账。不要仅凭同名判定组件属于本次运行。旧版方案的快照可能因新增教学内容而不再匹配；重新分析时核对并保留已有操作的标识和内容。课程教学内容变化或已完成互动被其他人修改时，保留现状并报告异常。
