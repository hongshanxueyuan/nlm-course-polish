# Chapter result and plan schema

This file is the authoritative pointer for the interaction objects in `chapter-result.json` and for the aggregate plan consumed by the existing writer. The chapter input, ownership rules, coverage states, and aggregation behavior are defined in `chapter-workflow.md`. The coursewide preanalysis schema and teaching principles are defined in `course-preanalysis.txt`; per-chapter design principles are defined in `chapter-interaction-design.txt`.

Chapter agents write `chapter-result.json` only. They do not write `proposed-plan.json`, access Studio, or publish course changes. `aggregate` owns the coursewide plan and validates the collected interaction objects against the local source snapshot.

## Chapter result envelope

Save UTF-8 JSON at the result path assigned to this chapter in `chapter-jobs.json`. Echo the course fingerprint and chapter input fingerprint without changing them. Include each sequential in the chapter packet exactly once, in packet order. Do not include any other chapter’s interactions.

```json
{
  "chapter": "Studio chapter locator from chapter-input.json",
  "source_fingerprint": "unchanged course fingerprint",
  "input_fingerprint": "unchanged chapter input fingerprint",
  "status": "complete",
  "sections": [
    {
      "section": "Studio sequential locator",
      "status": "designed",
      "interaction_ids": ["stable coursewide interaction id"]
    }
  ],
  "interactions": [
    {
      "id": "stable coursewide interaction id",
      "section": "Studio sequential locator",
      "vertical": "same sequential’s 在线训战 vertical locator",
      "type": "voting",
      "title": "【投一投】互动主题",
      "question": "【投一投】根据实际经验选择最常见的困难（最多选择2项）",
      "answers": ["困难名称：具体场景说明。", "另一困难：具体场景说明。"],
      "min_selections": 1,
      "max_selections": 2,
      "basis": "本章字幕依据及该互动的独立目标"
    }
  ]
}
```

Every interaction ID must be nonempty and unique across the full course. `section` and `vertical` must be the exact locators from the chapter packet. The vertical must be that section’s confirmed online training unit. Each designed section references exactly one interaction ID, and the interaction list must contain exactly the referenced items. There is at most one interaction per generation target section.

Use the deterministic ID format `interaction:{chapter.locator}:{section.locator}`, substituting the exact locators from this chapter packet. The format binds each ID to its owner even though chapter agents cannot inspect one another’s outputs.

Each result interaction must have nonempty `id`, `section`, `vertical`, `type`, `title`, and `basis`. `basis` states both the course evidence and the independent learning goal. Supported types and fields are:

- `survey`: `title`, `prompt`, `questions`, and `answers`. Title and prompt use the same complete `【小调查】` title and explain the two scale extremes. `questions` contains specific research items; `answers` is `["1", "2", "3", "4", "5"]` or `["1", "3", "5"]` for all items.
- `voting`: `question`, `answers`, `min_selections`, and `max_selections`. The question line starts with `【投一投】` and includes the prompt and single/multiple-selection limit. Each answer uses “option name: concrete scenario”.
- `discussion`: `question`, with optional `discussion_category` and `discussion_target`. `title` starts with `【讨论广场】`. The question is a concise paragraph with a learning-point lead-in, task, and lightweight peer action.
- `word_cloud`: `instructions` and integer `num_inputs` from 1 to 3. `title` starts with `【小调查】`; instructions include a short example and requested word count.
- `debate`: `scenario`, `boundary`, `positive_title`, `positive_description`, `negative_title`, and `negative_description`. `title` starts with `【辩一辩】`.

Exact component wording, audience adaptation, source restrictions, interaction quotas, and chapter result states are specified in `chapter-interaction-design.txt` and `chapter-workflow.md`. Do not turn an interaction into a knowledge quiz or add an interaction for a non-target section.

## Aggregate plan

After validating all chapter results, `aggregate` writes `proposed-plan.json` when at least one interaction passes local validation. The plan keeps the original `source_fingerprint`, includes all Studio sections, and contains only accepted interactions. It also records coordinator ownership, aggregate status, and per-section outcomes for review.

The aggregate plan also carries `caption_fingerprint`, a digest of each live `imagesgallery` block’s vertical locator, original list index, and unmodified caption text. Local `validate` and `run --plan` verify this digest against the current runtime source, so reordering caption pages invalidates a newly generated plan even though the legacy `source_fingerprint` remains unchanged. Plans from the previous schema that do not carry this field remain compatible.

The plan’s `course_analysis` is derived from `preanalysis.json`: it carries `facts`, `inferences`, audience and chapter context, plus all sequential records with their original locator, goal, basis, and `kind`. Preserve an explicit supported `importance` value. Only when `importance` is absent, derive the legacy value from `kind`: `body` → `普通`, `overview` → `概述`, `unknown` → `其他`. Preserve `kind` in the section record.

`section_statuses` records the chapter and section locators, result status, interaction IDs, and reasons. Do not interpret missing, stale, failed, invalid, duplicate-ID, unclassified, or source-unavailable results as no demand. A valid interaction from a partial chapter can remain in a partial course plan. If no interaction validates, no `proposed-plan.json` is written; inspect `aggregation.json` and `design-report.md` for the reason.

Do not manually combine chapter outputs. Rerun `aggregate` after correcting a chapter artifact, then run the local `validate` command against `proposed-plan.json`. `validate` reads the local snapshot and plan only. The existing `run --plan` entry performs platform writes; interaction-writing behavior is unchanged, and plans without the optional caption digest remain compatible. Before any requested update, use `validate`, then use `run --plan` and verify Studio state as described in `SKILL.md` and `collect-mcp.md`.
