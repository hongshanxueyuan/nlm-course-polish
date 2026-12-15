# Agent handoff protocol

This reference governs the coordinator and the two analysis stages. `course-preanalysis.txt` owns coursewide diagnosis. `chapter-interaction-design.txt` owns the design of one chapter at a time. The packet, status, and aggregation contract in `chapter-workflow.md` is authoritative for chapter eligibility and result handling; `analysis-plan.md` is authoritative for interaction fields. `SKILL.md` step 7 owns the post-quiz writer contract.

## 1. Coursewide preanalysis

Start one fresh-context agent for the whole-course diagnostic. Give it only the current user request, the absolute path to this run’s `analysis-input.json`, the absolute path to `prompts/course-preanalysis.txt`, and the work directory plus the two requested output paths. Do not paste the snapshot or prompt into the dispatch message.

Require the agent to read the snapshot and prompt in its own context, distinguish course facts from inferences, classify every Studio chapter and sequential, and save only `course-diagnostic.md` and `preanalysis.json`. It must not draft interaction copy, select generation targets, or call Studio write/publish operations. Ask it to return a brief status, course and audience summary, evidence gaps, and the absolute paths to both files.

Before scheduling chapters, confirm both files exist and `preanalysis.json` preserves the snapshot fingerprint and covers every Studio chapter and sequential. Run `prepare-chapters`; fix an invalid preanalysis before dispatching chapter work. Do not infer classifications or repair missing course evidence on the agent’s behalf.

## 2. Chapter dispatch

Read the latest `chapter-jobs.json` as coordinator-owned scheduling data. Dispatch only entries listed in its ordered `batches`. Run at most three chapter agents at once, wait until every agent in the current batch has returned or failed, then continue to the next batch.

For each scheduled chapter, give its fresh-context agent only:

- the user’s specific request;
- that entry’s absolute `chapter-input.json` path;
- absolute paths to `prompts/chapter-interaction-design.txt`, `references/chapter-workflow.md`, and `references/analysis-plan.md`;
- that entry’s absolute `chapter-report.md` and `chapter-result.json` output paths.

Tell the agent to copy the packet’s `input_fingerprint` unchanged into `chapter-result.json`, alongside its chapter locator and course `source_fingerprint`.

Do not provide the full snapshot, course preanalysis, manifest, another chapter’s path, or other chapter reports/results. Do not paste chapter content or prompt text into the dispatch message. The agent must read its packet and references itself, use only its own chapter context, write only its two assigned artifacts, and never access or modify Studio. It returns a short status, artifact paths, interaction count, discussion/quota check, and skipped or failed reasons. Do not ask the agent to create or edit the coursewide plan.

An agent must mark an uncompleted target skipped or failed with a reason, and preserve individually valid designs for other targets in its chapter as the result contract permits. If an agent fails, produces malformed output, or does not return, do not fabricate a successful result. Continue with independent chapter jobs and let `aggregate` record the missing or invalid chapter.

## 3. Aggregate and verify

After all batches finish, run `aggregate`. The coordinator validates the shared snapshot, preanalysis, current packet files, manifest ownership and batch order before reading results. A corrupted or stale shared source, manifest, packet set, or final plan contract makes aggregation unsafe and must be reported. A failure confined to one chapter must remain explicit while other chapters with valid results remain eligible for a partial plan.

Check `aggregation.json` and `design-report.md` for every chapter and sequential status, failure reason, and report path. Confirm the plan exists only when at least one interaction passed local validation. Then run `validate` against `proposed-plan.json`; it checks the snapshot, aggregate summary, section statuses, and source-gap rules locally without contacting Studio. If the snapshot has source gaps, the coordinator plan must be `partial`, include every section status, and mark each affected section with a safe no-interaction status; see `chapter-workflow.md` for the accepted statuses. A missing, stale, failed, invalid, or source-unavailable result is never interpreted as an ordinary skip. Do not use `run --plan` for validation because it proceeds to platform operations after its own preflight.

If the user requested a platform update, wait until every analysis batch has ended, then pass the validated aggregate plan to the normal `run --plan` entry point. The command repeats local checks before connecting to Studio; perform all Studio reads, writes, readbacks, and publication serially. Replace the recognized post-quiz interactions or append when none exist. Publish a target only after the new interaction contents and final component order are confirmed; do not publish a failed or unconfirmed target. Continue with independent sections and verify each affected component, order, and publication state. Otherwise stop after the plan is verified. See `SKILL.md` step 7 and `collect-mcp.md` for replacement checkpoints and Studio readback details.

In the user-facing summary, report artifact paths, counts by interaction type, discussion counts by chapter, and all blocked, failed, or partial statuses. Do not return course text, prompt contents, the full report/plan, or credentials unless the user asks for those details.
