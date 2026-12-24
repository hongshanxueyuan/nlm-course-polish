# 课程互动工作流

内容分析和文案生成使用当前会话模型，不配置其他模型或调用独立的模型服务。脚本只负责课程来源、结构整理、方案校验和 Studio 操作。以下命令在本 skill 目录运行，课程地址和工作区贯穿同一次任务；Python 与认证配置见[课程来源采集](collect-mcp.md)。

## 定位课程与采集

获取用户提供的 HTTPS 课程地址，选择工作区并运行：

```text
python -m scripts.nlm_course_polish locate <课程地址> --work-root <工作区>
```

记录返回的课程标识、租户、环境和工作目录。按[课程来源采集](collect-mcp.md#保存实时课程-mcp-来源)获取本次实时来源，再运行：

```text
python -m scripts.nlm_course_polish run <课程地址> --work-root <工作区>
```

该入口在未提供方案时只采集、核对来源并生成工作目录中的 `analysis-input.json`，返回 `analysis_required`；不写入课程。来源身份、环境、结构或新鲜度不可确认时停止并说明原因，不使用旧快照冒充实时内容。

## 整课预分析

读取本次 `analysis-input.json`，按[整课分析](generation.md#整课分析)保存 `course-diagnostic.md` 和 `preanalysis.json`。诊断覆盖所有章和节；预分析使用 UTF-8，原样保留快照指纹和 Studio 定位符，格式如下：

```json
{
  "source_fingerprint": "analysis-input.json 中的原值",
  "course_analysis": {
    "facts": ["课程明确提供的信息"],
    "inferences": ["有依据的推断"],
    "audience": {
      "type": "在岗实战型",
      "evidence_kind": "fact",
      "basis": "受众类型的判断依据"
    },
    "chapters": [
      {
        "chapter": "Studio 章定位符",
        "goal": "本章教学目标",
        "conclusions": ["与本章有关的结论"]
      }
    ],
    "sections": [
      {
        "section": "Studio 节定位符",
        "goal": "本节教学目标",
        "basis": "判断依据或资料不足的说明",
        "kind": "body",
        "importance": "普通"
      }
    ]
  }
}
```

`facts` 至少包含一条课程事实，`inferences` 可以为空。`audience.type` 使用在岗实战型、零基础预演型或角色转型型；`evidence_kind` 使用 `fact`、`inference` 或 `default`，默认类型为在岗实战型。逐章、逐节各覆盖一次，不猜测定位符；`kind` 为 `body`、`overview` 或 `unknown`。`importance` 可省略，填写时为重点、普通、概述或其他。资料不足时保留不确定性，不将缺口当成概述。

## 逐章设计

预分析完成后运行：

```text
python -m scripts.nlm_course_polish prepare-chapters <课程地址> --work-root <工作区>
```

按 `chapter-jobs.json` 的批次顺序处理已安排的章节，并保留所有未安排章、节的状态。脚本按真实父子关系筛选：同一正文节同时有唯一的「赋能内容」和「在线训战」单元，且该节有可确认的有声幻灯片字幕，才生成互动；训战启程、训战总结／输出、独立满意度调查章及概述节不生成。按页保留字幕顺序；缺失、分类不明或单元归属不明确时记录具体原因，不用其他内容替代。完整筛选和状态规则见[章节工作流](chapter-workflow.md)。

根据清单中每章的 `input_file` 读取其 `chapter-input.json`，按[章节互动设计](generation.md#章节互动设计)及[方案格式](analysis-plan.md)生成本章的 `chapter-report.md` 和 `chapter-result.json`，写入该条目的 `report_file` 和 `result_file`。每次只以本章包作为章节教学正文，按原有小节顺序记录结果，不将其他章内容作为生成依据。

顺序处理时由当前会话直接完成。宿主允许且用户要求并行时，可按清单批次使用继承当前会话模型与推理设置的独立子智能体，每章只提供本章包、用户要求、内容和格式参考及本章输出路径；每批最多三章，当前批次全部结束后才开始下一批。章节任务只生成自己的报告和结果，不操作 Studio 或修改整课方案。

对每章检查覆盖、互动数量和文案质量；无法生成的目标保留明确的原因，不伪造成功。允许其他独立章节继续；全部章节任务结束后再汇总，不在设计期间写入课程。

## 汇总与校验

```text
python -m scripts.nlm_course_polish aggregate <课程地址> --work-root <工作区>
```

检查 `aggregation.json` 和 `design-report.md`：每章、每节应区分正常跳过、来源缺口、未分类、缺失、过期或失败。有至少一个有效互动时生成 `proposed-plan.json`，无有效互动时说明原因。部分章节失败不等于无互动需求；有效章节可形成部分方案。共享来源、清单或方案损坏时停止。

存在方案时运行：

```text
python -m scripts.nlm_course_polish validate <课程地址> --work-root <工作区> --plan <工作目录>/proposed-plan.json
```

该校验只检查本地数据，不访问或修改 Studio。修正无效的章节结果后重新汇总并校验；无法修正时保留状态并报告。只有返回 `valid`，且用户明确要求修改课程，才进入更新流程。

## 更新与发布

全部章节任务结束、方案通过本地校验且用户要求更新时，按[课程来源采集](collect-mcp.md#保存实时课程-mcp-来源)重新获取两份实时来源；采集失败时停止，不沿用旧来源执行更新。然后运行：

```text
python -m scripts.nlm_course_polish run <课程地址> --work-root <工作区> --plan <工作目录>/proposed-plan.json
```

写入前重新核对课程身份、结构、来源及字幕顺序。只处理目标节「在线训战」单元最后一道题之后的互动：删除该位置所有可确认的旧互动，包括课程满意度组件，再安装本次唯一的新互动；没有旧互动时追加。保留题目、题间互动、题后非互动组件及其原有相对顺序，不修改非目标节或独立满意度调查章。

各目标的删除、创建、回读和发布串行执行；只有新互动内容及最终组件顺序均已确认后才发布。目标类型、边界或操作状态无法确认时停止该节并报告，其他独立目标可继续。续跑前根据保存的操作状态与当前 Studio 对账，不重复删除或创建；详细检查点、来源缺口及发布回读见[课程来源采集](collect-mcp.md#题后互动替换串行写入与发布门槛)。

## 汇报结果

用 Markdown 表格按课程顺序列出目标小节，每行写章、节、组件类型和实际状态。若有无法生成或处理的目标，也在表格中标明状态和原因；组件类型尚未确定时不猜测。正常跳过的导学、特殊章节等可在表格外简要说明。

表格以课程快照中的名称、聚合方案和逐节状态为依据。仅完成分析时，对设计成功的小节标记「已设计，未写入」；发生平台操作时，结合 `result.json` 中对应小节的组件和发布回读结果，区分已发布并核验、未发布、未核验和失败，不把设计或创建成功写成发布成功。存在替换或追加时说明实际操作。

在表格外汇总各类互动数量及每章讨论数量，区分设计数量与实际完成数量，并说明未完成目标和原因。课程诊断已生成时可提供其可点击链接；设计报告、聚合状态和方案仍按前述步骤保存，默认不在最终汇报中输出这些文件的链接或路径。用户要求查看其位置时可用纯文本提供。
