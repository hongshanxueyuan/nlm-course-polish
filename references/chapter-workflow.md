# Chapter packet and aggregation contract

This file is authoritative for chapter input, per-chapter output, coverage states, and aggregation. `scripts/chapter_analysis.py` performs the structural filter and validates the same contract. The prompt files own teaching analysis and interaction wording; this file does not restate those rules. `SKILL.md` step 7 owns the post-quiz replacement and checkpoint contract for platform writes.

## Structural filter

The script follows the ordered Studio tree `course → chapter → sequential → vertical`. A section is structurally paired only when that same sequential has direct vertical children named `赋能内容` and `在线训战`, after trimming leading and trailing whitespace. Units in different sections are never paired. Special chapter-name matching and its normalized spellings are maintained in `SPECIAL_CHAPTER_NAMES` and `_is_special_chapter()` in `scripts/chapter_analysis.py`; the prompt does not choose target chapters.

The coursewide preanalysis supplies the section kind: `body`, `overview`, or `unknown`. Only a `body` section with a structural pair and one unambiguous unit of each kind can become a generation target. `overview` is a normal skip even if the two unit names are present. `unknown` remains unresolved when the section has a structural pair.

## Caption source

For each section in a scheduled chapter, the script follows the enabling-unit locator to the matching live runtime vertical. It selects blocks whose `category` is exactly `imagesgallery`, keeps their runtime list order and unmodified `text`, and preserves each block's order index. Studio parent locators establish the unit relationship; Gallery titles, leaf position, HTML, and block text from other categories never select or replace the caption source.

If a target has no Gallery, empty or unreadable Gallery text, an unavailable runtime unit, malformed runtime content, or ambiguous enabling/training units, it remains a structural target with a non-generatable status and reason. No fallback caption is used. A chapter task is created only when it has at least one generation target with confirmed captions; other target gaps remain in its packet or chapter coverage record.

## Chapter packet

`prepare-chapters` reads the captured `analysis-input.json` and matching `preanalysis.json`. It writes `chapter-jobs.json` and a separate `chapters/<chapter-and-input-digest>/chapter-input.json` for each scheduled chapter. Each packet carries:

- the `input_fingerprint` digest, computed from the packet body without that field and repeated in the matching manifest entry;
- the unchanged course `source_fingerprint`;
- this chapter's locator, name, order, goal, and short chapter conclusions;
- the audience type and whether it is a fact, inference, or default;
- this chapter's ordered section locators, names, kind, goal, basis, structural and generation target flags, eligibility status, and unique unit locators where confirmed;
- Gallery caption text only, with source order, for this chapter's sections.

The packet contains no other chapter's locator, teaching text, report, interaction, or plan path. Non-target body captions may support chapter-level planning but their section flags remain false. Overview captions are omitted. The coordinator retains the complete course snapshot and manifest.

Each manifest chapter entry records its status, section coverage, input digest and isolated result/report paths. The manifest records `artifact_owner: "course-polish-coordinator"`, the unchanged course fingerprint, and ordered `batches`; no batch contains more than three chapter locators. Normal chapter statuses include `excluded_special_chapter`, `no_structural_target`, and `no_generation_target`. Unresolved statuses include `unclassified_target` and `target_source_unavailable`. Section statuses distinguish `overview`, `no_structural_pair`, `classification_unavailable`, unit ambiguity, runtime-source gaps, `gallery_missing`, `gallery_caption_empty_or_unreadable`, and `ready`.

## Chapter result

Each chapter agent writes its own `chapter-report.md` and `chapter-result.json`. The result echoes its owner chapter locator, the unchanged course fingerprint, and the packet's `input_fingerprint` unchanged. The coordinator recomputes the digest after excluding the echoed field and confirms it matches both the packet and manifest entry. The result covers every section locator in its packet exactly once and contains only that chapter's interactions.

The JSON shape is:

```json
{
  "chapter": "Studio chapter locator",
  "source_fingerprint": "unchanged course fingerprint",
  "input_fingerprint": "this chapter input digest",
  "status": "complete",
  "sections": [
    {
      "section": "Studio sequential locator",
      "status": "designed",
      "interaction_ids": ["stable interaction id"]
    }
  ],
  "interactions": ["complete interaction objects; see analysis-plan.md"]
}
```

Section statuses are `designed`, `skipped`, `not_target`, or `failed`. A designed section has exactly one matching interaction ID. A structural target that cannot be generated is `skipped` with a reason. An overview or structural non-target is `not_target`. A failed generation target has `failed` and a reason. No interaction may be assigned outside a generation target or to a different `vertical` locator.

Overall `complete` means every generation target in the packet has one interaction, the chapter has exactly one discussion, and discussion plus debate count is at most two. `partial` requires a reason and preserves any individually valid completed interactions and section statuses; when a partial result retains interactions, it must still contain exactly one discussion. An empty partial result may have no discussion. `failed` requires a reason and an empty `interactions` array. A partial result does not claim that skipped or failed targets are complete.

## Aggregation and status

`aggregate` recomputes expected chapter packets from the snapshot and preanalysis before accepting results. It verifies:

- complete ordered chapter and section coverage, parent-child ownership, and a valid batch list capped at three;
- packet content and digest against the current snapshot and its chapter locator;
- chapter owner, course source fingerprint, and chapter input fingerprint for each result;
- every section status, section locator, interaction ID reference, and target vertical;
- coursewide interaction ID uniqueness and `_plan` field validation.

Aggregation outcomes keep normal skips distinct from `source_unavailable`, `unclassified`, `missing`, `stale`, `wrong_owner`, `failed`, `invalid`, and `duplicate_interaction_id`. A missing or stale result cannot be treated as no demand. A duplicate ID marks and removes only the sections that use it. Other sections from an affected chapter remain eligible when the chapter still has exactly one confirmed discussion. If removing the duplicate makes that quota impossible, the remaining designed sections are marked `invalid_plan` and withheld. Interactions from failed, stale, wrongly owned, or otherwise invalid chapter outputs are excluded; independent confirmed results continue to aggregate.

`aggregation.json` names the coordinator as artifact owner, preserves the course fingerprint, and records every chapter and section status with its locator. `design-report.md` combines the course diagnostic, chapter reports, statuses, and reasons. The aggregator maps an explicit valid preanalysis `importance` to the legacy plan enum; when absent it maps `body → 普通`, `overview → 概述`, and `unknown → 其他`, while preserving the new `kind` field.

`proposed-plan.json` includes all Studio sections, their statuses, the unchanged course fingerprint, the ordered-caption `caption_fingerprint`, and only locally validated interactions. It is written when at least one interaction validates, including a partial plan when other results failed. No plan file is written when no interaction validates or when the shared source, manifest, or final plan contract is invalid.

Run `validate` after aggregation. It checks the local snapshot, plan, aggregation summary, complete section-status coverage, and any source gaps without contacting Studio. If `analysis-input.json` contains `source_gaps`, the plan must be marked `partial`, cover every Studio section, and contain no interaction IDs for each affected section. Such a section must have one of these safe statuses: `skipped`, `failed`, `classification_unavailable`, `ambiguous_enabling_unit`, `ambiguous_training_unit`, `gallery_missing`, `gallery_caption_empty_or_unreadable`, `result_unavailable`, `invalid_plan`, or `duplicate_interaction_id`. A source gap on an ordinary non-target section may instead use `overview`, `no_structural_pair`, `excluded_special_chapter`, or `not_target`. An unrepresented gap, an executable interaction for a gapped section, or a plan without the required aggregate status fails local validation before Studio access.

If the user requested a platform update, run `run --plan` only after `validate` returns `valid`. The entry repeats the local preflight before connecting to Studio and then checks the live course and runtime caption digest. Platform writes and their readbacks run serially. A target is published only after its replacement interaction content and final component order are confirmed; a failed or unconfirmed target remains unpublished, and other independent targets continue. See `SKILL.md` step 7 and `collect-mcp.md` for the Studio write and readback procedure.
