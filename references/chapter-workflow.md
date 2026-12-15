# 章节包与聚合约定

本文件是章节输入、逐章输出、覆盖状态和聚合规则的权威说明。`scripts/chapter_analysis.py` 会执行结构筛选并校验同一套约定。提示词文件负责教学分析和互动文案；`SKILL.md` 第 7 步负责题后替换及平台写入检查点。

## 结构筛选

脚本按 Studio 的有序树 `course → chapter → sequential → vertical` 遍历课程。只有同一个 `sequential` 直接包含名为 `赋能内容` 和 `在线训战` 的 vertical 子单元时，该小节才算结构配对；比较名称前会去除首尾空格。不同小节中的单元不会互相配对。特殊章节名称及其规范化形式由 `scripts/chapter_analysis.py` 中的 `SPECIAL_CHAPTER_NAMES` 和 `_is_special_chapter()` 维护；提示词不负责选择目标章节。

课程预分析为小节标注 `kind`：`body`、`overview` 或 `unknown`。只有 `body` 小节同时满足结构配对，且两种单元各自唯一明确，才可成为互动生成目标。小节标记为 overview 时，即使存在这两个单元也按正常跳过处理；若标记为 unknown 且结构配对成立，则保留为未解决状态。

## 字幕来源

对已排期章节中的每个小节，脚本根据赋能单元定位符找到对应的实时运行时 vertical。只选取 `category` 严格等于 `imagesgallery` 的内容块，保留运行时列表顺序、原始 `text` 和每块的原始序号。Studio 父级定位符用于确认单元归属；不会使用 imagesgallery 组件标题、叶子位置、HTML 或其他类别内容来选择或替代字幕。

若目标节没有 imagesgallery 组件、字幕为空或不可读、运行时单元不可用、运行时内容格式错误，或赋能／训战单元归属不唯一，该节仍记录为结构目标，并附上不可生成状态和原因。不会回退到其他字幕来源。只有至少有一个生成目标且字幕已确认的章节才会创建章节任务；其他目标节的缺口仍记录在章节包或覆盖清单中。

## 章节包

`prepare-chapters` 读取已采集的 `analysis-input.json` 和匹配的 `preanalysis.json`。它会生成 `chapter-jobs.json`，并为每个已排期章节单独写入 `chapters/<chapter-and-input-digest>/chapter-input.json`。每个章节包包含：

- `input_fingerprint`：从不含该字段的章节包正文计算出的摘要，并在对应清单条目中重复记录；
- 未变化的课程 `source_fingerprint`；
- 本章定位符、名称、顺序、教学目标和简短结论；
- 受众类型，以及该判断属于事实、推断还是默认；
- 本章有序排列的小节定位符、名称、类型、教学目标、依据、结构目标和生成目标标记、资格状态，以及确认后的唯一单元定位符；
- 本章小节的 imagesgallery 字幕文本及其原始顺序。

章节包不包含其他章节的定位符、教学文本、报告、互动或方案路径。非目标正文节字幕可用于理解本章规划，但这些小节的目标标记仍为 false。概述节字幕不纳入章节包。完整课程快照和清单由协调方保留。

每个清单章节条目记录章节状态、小节覆盖、输入摘要以及隔离的结果和报告路径。清单记录 `artifact_owner: "course-polish-coordinator"`、未变化的课程指纹和有序 `batches`；每批最多三个章节。常规章节状态包括 `excluded_special_chapter`、`no_structural_target` 和 `no_generation_target`。未解决状态包括 `unclassified_target` 和 `target_source_unavailable`。小节状态区分 `overview`、`no_structural_pair`、`classification_unavailable`、单元归属不明确、运行时来源缺口、`gallery_missing`、`gallery_caption_empty_or_unreadable` 和 `ready`。

## 章节结果

每个章节智能体分别写入自己的 `chapter-report.md` 和 `chapter-result.json`。结果原样回显所属章节定位符、未变化的课程来源指纹和章节包的 `input_fingerprint`。协调方移除结果中回显的指纹字段后重新计算摘要，并确认其与章节包和清单条目一致。结果必须按章节包顺序恰好覆盖每个小节一次，且只包含本章互动。

结果 JSON 结构如下：

```json
{
  "chapter": "Studio 章节定位符",
  "source_fingerprint": "原样回显的课程来源指纹",
  "input_fingerprint": "原样回显的本章输入摘要",
  "status": "complete",
  "sections": [
    {
      "section": "Studio 小节定位符",
      "status": "designed",
      "interaction_ids": ["稳定的互动标识"]
    }
  ],
  "interactions": ["完整互动对象；字段见 analysis-plan.md"]
}
```

小节状态为 `designed`、`skipped`、`not_target` 或 `failed`。`designed` 小节必须恰好引用一个对应的互动 ID。结构上属于目标、但无法生成互动的小节用 `skipped` 并说明原因。概述节或结构上非目标节用 `not_target`。生成目标设计失败时用 `failed` 并说明原因。不得给非生成目标或其他 `vertical` 定位符分配互动。

总体 `complete` 表示章节包中的每个生成目标都有一个互动、本章恰好有一个讨论，且讨论与辩论合计不超过两个。`partial` 必须说明原因，并保留单独有效的互动及小节状态；若部分结果保留了互动，仍须恰好包含一个讨论。没有任何有效互动的空 `partial` 结果可以不含讨论。`failed` 必须说明原因，且 `interactions` 为空。部分结果不得声称跳过或失败的小节已经完成。

## 聚合与状态

`aggregate` 在接纳章节结果前，会根据快照和预分析重新计算应有的章节包，并校验：

- 章节和小节的完整有序覆盖、父子归属，以及每批最多三个章节的有效批次清单；
- 章节包内容和摘要与当前快照及章节定位符一致；
- 每个结果的章节归属、课程来源指纹和章节输入指纹；
- 每个小节状态、定位符、互动 ID 引用和目标 vertical；
- 全课程互动 ID 唯一性及 `_plan` 字段。

聚合结果会将正常跳过与 `source_unavailable`、`unclassified`、`missing`、`stale`、`wrong_owner`、`failed`、`invalid` 和 `duplicate_interaction_id` 区分开。缺失或过期结果不能当作无需互动。ID 重复时，只标记并移除使用重复 ID 的小节；受影响章节中的其他小节，只要仍有且仅有一个已确认的讨论，就可以继续参与聚合。如果移除重复互动后无法满足讨论配额，该章其余已设计小节也标记为 `invalid_plan` 并暂不纳入方案。来自失败、过期、归属错误或其他无效章节结果的互动会被排除；其他独立且已确认的结果仍可继续聚合。

`aggregation.json` 记录协调方为产物负责人、课程来源指纹，以及每个章节和小节的定位符与状态。`design-report.md` 汇总课程诊断、章节报告、状态和原因。聚合器会保留有效预分析中的 `importance`；如果未提供该值，则从 `kind` 映射旧版方案枚举：`body` → `普通`、`overview` → `概述`、`unknown` → `其他`，并保留小节记录中的 `kind`。

`proposed-plan.json` 包含 Studio 中的全部小节、每节状态、未变化的课程来源指纹、有序字幕的 `caption_fingerprint`，以及仅通过本地校验的互动。至少一个互动有效时就会写入方案，即使其他结果失败，也可以生成部分方案。如果没有有效互动，或共享来源、清单或最终方案约定无效，则不写入方案。

聚合完成后运行 `validate`。该命令在不访问 Studio 的情况下，检查本地快照、方案、聚合摘要、完整小节状态覆盖以及来源缺口。如果 `analysis-input.json` 含 `source_gaps`，方案必须标记为 `partial`、覆盖 Studio 全部小节，并且受影响小节不得带有互动 ID。此类小节必须使用以下安全状态之一：`skipped`、`failed`、`classification_unavailable`、`ambiguous_enabling_unit`、`ambiguous_training_unit`、`gallery_missing`、`gallery_caption_empty_or_unreadable`、`result_unavailable`、`invalid_plan` 或 `duplicate_interaction_id`。若来源缺口位于普通非目标小节，也可使用 `overview`、`no_structural_pair`、`excluded_special_chapter` 或 `not_target`。缺口未被记录、缺口小节仍有可执行互动，或方案缺少所需聚合状态时，本地校验会在访问 Studio 前失败。

用户要求更新平台时，只有 `validate` 返回 `valid` 后才运行 `run --plan`。该入口连接 Studio 前会再次执行本地预检，随后核对实时课程和字幕来源。平台写入及回读按顺序执行。只有确认替换互动内容和最终组件顺序后才发布目标；失败或未确认的小节不发布，其他独立小节继续处理。写入与回读细节见 `SKILL.md` 第 7 步和 `collect-mcp.md`。
