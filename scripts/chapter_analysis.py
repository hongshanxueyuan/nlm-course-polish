from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from .course_polish import WorkflowError, _atomic_json, _gallery_caption_fingerprint, _plan


SPECIAL_CHAPTER_NAMES = {
    "训战启程",
    "训战总结",
    "训战输出",
    "训战总结输出",
    "训战总结训战输出",
    "满意度调查",
    "课程满意度调查",
}


def _fail(code: str, message: str) -> None:
    raise WorkflowError(code, message)


def _read_json(path: Path, code: str, message: str) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise WorkflowError(code, message) from exc


def _digest(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _safe_component(locator: str) -> str:
    return hashlib.sha256(locator.encode("utf-8")).hexdigest()[:16]


def _normal_chapter_name(value: str) -> str:
    return re.sub(r"[\s/／·]+", "", value)


def _is_special_chapter(name: str) -> bool:
    normalized = _normal_chapter_name(name)
    return normalized in SPECIAL_CHAPTER_NAMES or normalized == "训战总结与输出"


def _validate_snapshot(snapshot: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    if (not isinstance(snapshot, dict)
            or not isinstance(snapshot.get("source_fingerprint"), str)
            or not isinstance(snapshot.get("studio"), dict)
            or not isinstance(snapshot.get("runtime"), dict)):
        _fail("invalid_snapshot", "本地课程快照缺少课程指纹、Studio 结构或实时来源。")
    return snapshot["studio"], snapshot["runtime"]


def _validate_preanalysis(snapshot: dict[str, Any], preanalysis: Any,
                          studio: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(preanalysis, dict) or preanalysis.get("source_fingerprint") != snapshot["source_fingerprint"]:
        _fail("invalid_preanalysis", "整课预分析与本次课程快照不一致，需要重新分析。")
    analysis = preanalysis.get("course_analysis")
    if not isinstance(analysis, dict):
        _fail("invalid_preanalysis", "整课预分析缺少 course_analysis。")
    facts = analysis.get("facts")
    inferences = analysis.get("inferences")
    if (not isinstance(facts, list) or not facts
            or any(not isinstance(item, str) or not item.strip() for item in facts)
            or not isinstance(inferences, list)
            or any(not isinstance(item, str) for item in inferences)):
        _fail("invalid_preanalysis", "整课预分析必须区分非空课程事实和推断。")

    audience = analysis.get("audience")
    audience_types = {"在岗实战型", "零基础预演型", "角色转型型"}
    if (not isinstance(audience, dict) or audience.get("type") not in audience_types
            or audience.get("evidence_kind") not in {"fact", "inference", "default"}
            or not isinstance(audience.get("basis"), str) or not audience["basis"].strip()):
        _fail("invalid_preanalysis", "整课预分析必须说明受众类型及其事实、推断或默认依据。")
    if audience["evidence_kind"] == "default" and audience["type"] != "在岗实战型":
        _fail("invalid_preanalysis", "受众信息不足时必须使用在岗实战型默认值。")

    chapter_ids = [locator for locator, node in studio.items() if node.get("category") == "chapter"]
    section_ids = [locator for locator, node in studio.items() if node.get("category") == "sequential"]
    chapter_contexts = analysis.get("chapters")
    sections = analysis.get("sections")
    if not isinstance(chapter_contexts, list) or not isinstance(sections, list):
        _fail("invalid_preanalysis", "整课预分析必须覆盖全部章和节。")
    chapter_keys = [item.get("chapter") if isinstance(item, dict) else None for item in chapter_contexts]
    section_keys = [item.get("section") if isinstance(item, dict) else None for item in sections]
    if (len(chapter_keys) != len(set(chapter_keys)) or set(chapter_keys) != set(chapter_ids)
            or len(section_keys) != len(set(section_keys)) or set(section_keys) != set(section_ids)):
        _fail("invalid_preanalysis", "整课预分析的章或节定位不完整、重复或已过期。")
    if any(not isinstance(item, dict) or not isinstance(item.get("goal"), str)
           or not item["goal"].strip()
           or not isinstance(item.get("conclusions", []), list)
           or any(not isinstance(note, str) for note in item.get("conclusions", []))
           for item in chapter_contexts):
        _fail("invalid_preanalysis", "每章预分析必须说明教学目标及本章结论。")
    kinds = {"body", "overview", "unknown"}
    if any(not isinstance(item, dict) or not isinstance(item.get("goal"), str)
           or not item["goal"].strip() or not isinstance(item.get("basis"), str)
           or not item["basis"].strip() or item.get("kind") not in kinds
           for item in sections):
        _fail("invalid_preanalysis", "每节预分析必须说明目标、依据和正文／概述／无法判断分类。")
    importance_values = {"重点", "普通", "概述", "其他"}
    if any("importance" in item and item["importance"] not in importance_values for item in sections):
        _fail("invalid_preanalysis", "逐节重要程度必须使用兼容的重要程度枚举。")
    return analysis


def _ordered_children(studio: dict[str, Any], parent_id: str, category: str) -> list[dict[str, Any]]:
    parent = studio.get(parent_id)
    if not isinstance(parent, dict) or not isinstance(parent.get("children"), list):
        _fail("structure_incomplete", "Studio 课程层级无法确认。")
    children = []
    for child_id in parent["children"]:
        child = studio.get(child_id)
        if not isinstance(child, dict) or child.get("parent") != parent_id:
            _fail("structure_incomplete", "Studio 子组件定位或父级无法确认。")
        if child.get("category") == category:
            children.append(child)
    return children


def _runtime_verticals(runtime: dict[str, Any]) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    chapters = runtime.get("chapters")
    if not isinstance(chapters, list):
        return result
    for chapter in chapters:
        if not isinstance(chapter, dict) or not isinstance(chapter.get("sections"), list):
            continue
        for section in chapter["sections"]:
            if not isinstance(section, dict) or not isinstance(section.get("verticals"), list):
                continue
            for vertical in section["verticals"]:
                if not isinstance(vertical, dict) or not isinstance(vertical.get("block_location"), str):
                    continue
                locator = vertical["block_location"]
                if locator in result:
                    _fail("source_mismatch", "实时赋能单元定位重复，无法确认字幕归属。")
                result[locator] = vertical
    return result


def _gallery_captions(unit_id: str | None, runtime_verticals: dict[str, dict[str, Any]]) -> tuple[list[dict[str, Any]], str]:
    if not unit_id:
        return [], "enabling_unit_unavailable"
    vertical = runtime_verticals.get(unit_id)
    if vertical is None:
        return [], "runtime_unit_missing"
    blocks = vertical.get("blocks")
    if not isinstance(blocks, list):
        return [], "runtime_content_unconfirmed"
    gallery = [(index, block) for index, block in enumerate(blocks)
               if isinstance(block, dict) and block.get("category") == "imagesgallery"]
    if not gallery:
        return [], "gallery_missing"
    captions = []
    for order, block in gallery:
        text = block.get("text")
        if not isinstance(text, str) or not text.strip():
            return [], "gallery_caption_empty_or_unreadable"
        captions.append({"order": order, "text": text})
    return captions, "available"


def _section_input(snapshot: dict[str, Any], studio: dict[str, Any], runtime_verticals: dict[str, dict[str, Any]],
                   section: dict[str, Any], classification: dict[str, Any], order: int,
                   *, include_captions: bool) -> dict[str, Any]:
    section_id = section["id"]
    units = _ordered_children(studio, section_id, "vertical")
    enabling = [unit for unit in units if unit["name"].strip() == "赋能内容"]
    training = [unit for unit in units if unit["name"].strip() == "在线训战"]
    structural_target = bool(enabling and training)
    record: dict[str, Any] = {
        "section": section_id,
        "name": section["name"],
        "order": order,
        "kind": classification["kind"],
        "goal": classification["goal"],
        "basis": classification["basis"],
        "structural_target": structural_target,
        "generation_target": False,
        "enabling_unit": enabling[0]["id"] if len(enabling) == 1 else None,
        "training_unit": training[0]["id"] if len(training) == 1 else None,
        "captions": [],
    }

    if classification["kind"] == "overview":
        record.update({"status": "overview", "caption_status": "not_provided_for_overview"})
        return record
    if classification["kind"] == "unknown" and structural_target:
        record.update({"status": "classification_unavailable", "caption_status": "not_provided"})
        return record
    if not structural_target:
        record["status"] = "no_structural_pair"
        if include_captions and classification["kind"] == "body" and len(enabling) == 1:
            captions, caption_status = _gallery_captions(enabling[0]["id"], runtime_verticals)
            record["captions"] = captions if caption_status == "available" else []
            record["caption_status"] = caption_status
        else:
            record["caption_status"] = "not_required"
        return record
    if classification["kind"] == "unknown":
        record.update({"status": "classification_unavailable", "caption_status": "not_provided"})
        return record
    if len(enabling) != 1:
        record.update({"status": "ambiguous_enabling_unit", "caption_status": "not_provided"})
        return record
    if len(training) != 1:
        record.update({"status": "ambiguous_training_unit", "caption_status": "not_provided"})
        return record

    captions, caption_status = _gallery_captions(enabling[0]["id"], runtime_verticals)
    record["caption_status"] = caption_status
    if caption_status != "available":
        record["status"] = caption_status
        return record
    record.update({"status": "ready", "generation_target": True})
    if include_captions:
        record["captions"] = captions
    return record


def prepare_chapter_inputs(work_dir: Path) -> dict[str, Any]:
    """Create structurally filtered, isolated chapter inputs for the host scheduler."""
    work_dir = Path(work_dir)
    snapshot = _read_json(work_dir / "analysis-input.json", "invalid_snapshot", "本地课程快照不可读取。")
    studio, runtime = _validate_snapshot(snapshot)
    preanalysis = _read_json(work_dir / "preanalysis.json", "invalid_preanalysis", "整课预分析文件不可读取。")
    course_analysis = _validate_preanalysis(snapshot, preanalysis, studio)
    context_by_chapter = {item["chapter"]: item for item in course_analysis["chapters"]}
    classification_by_section = {item["section"]: item for item in course_analysis["sections"]}
    runtime_verticals = _runtime_verticals(runtime)

    roots = [node for node in studio.values() if node.get("category") == "course" and node.get("parent") is None]
    if len(roots) != 1:
        _fail("structure_incomplete", "Studio 课程根节点无法确认。")
    chapters = _ordered_children(studio, roots[0]["id"], "chapter")
    manifest_chapters = []
    job_ids = []
    for chapter_order, chapter in enumerate(chapters):
        chapter_id = chapter["id"]
        section_nodes = _ordered_children(studio, chapter_id, "sequential")
        section_records = []
        for section_order, section in enumerate(section_nodes):
            classification = classification_by_section[section["id"]]
            section_records.append(
                _section_input(snapshot, studio, runtime_verticals, section, classification, section_order,
                               include_captions=True)
            )
        special = _is_special_chapter(chapter["name"])
        if special:
            status = "excluded_special_chapter"
            for section in section_records:
                section["generation_target"] = False
                section["status"] = "excluded_special_chapter"
                section["captions"] = []
        elif any(section["generation_target"] for section in section_records):
            status = "scheduled"
        elif any(section["structural_target"] and section["status"] == "classification_unavailable"
                 for section in section_records):
            status = "unclassified_target"
        elif any(section["structural_target"] and section["kind"] != "overview" for section in section_records):
            status = "target_source_unavailable"
        elif any(section["structural_target"] for section in section_records):
            status = "no_generation_target"
        else:
            status = "no_structural_target"

        entry: dict[str, Any] = {
            "chapter": chapter_id,
            "name": chapter["name"],
            "order": chapter_order,
            "status": status,
            "sections": [
                {key: section[key] for key in ("section", "name", "order", "kind", "structural_target",
                                               "generation_target", "status", "caption_status")}
                for section in section_records
            ],
        }
        if status == "scheduled":
            chapter_context = context_by_chapter[chapter_id]
            chapter_input = {
                "schema_version": 1,
                "source_fingerprint": snapshot["source_fingerprint"],
                "audience": {
                    "type": course_analysis["audience"]["type"],
                    "evidence_kind": course_analysis["audience"]["evidence_kind"],
                },
                "chapter": {
                    "locator": chapter_id,
                    "name": chapter["name"],
                    "order": chapter_order,
                    "goal": chapter_context["goal"],
                    "conclusions": chapter_context.get("conclusions", []),
                },
                "sections": section_records,
            }
            input_fingerprint = _digest(chapter_input)
            directory_name = f"{_safe_component(chapter_id)}-{input_fingerprint[:12]}"
            chapter_dir = Path("chapters") / directory_name
            entry.update({
                "input_file": (chapter_dir / "chapter-input.json").as_posix(),
                "input_fingerprint": input_fingerprint,
                "result_file": (chapter_dir / "chapter-result.json").as_posix(),
                "report_file": (chapter_dir / "chapter-report.md").as_posix(),
            })
            _atomic_json(work_dir / entry["input_file"], chapter_input)
            job_ids.append(chapter_id)
        manifest_chapters.append(entry)

    batches = [job_ids[index:index + 3] for index in range(0, len(job_ids), 3)]
    manifest = {
        "schema_version": 1,
        "artifact_owner": "course-polish-coordinator",
        "source_fingerprint": snapshot["source_fingerprint"],
        "max_concurrency": 3,
        "batches": batches,
        "chapters": manifest_chapters,
    }
    _atomic_json(work_dir / "chapter-jobs.json", manifest)
    return {
        "status": "ready",
        "work_dir": str(work_dir),
        "jobs_file": "chapter-jobs.json",
        "chapter_count": len(manifest_chapters),
        "scheduled_count": len(job_ids),
        "batch_count": len(batches),
        "blocked_count": sum(item["status"] in {"target_source_unavailable", "unclassified_target"}
                             for item in manifest_chapters),
    }


def _safe_artifact_path(work_dir: Path, value: Any) -> Path:
    if not isinstance(value, str) or not value:
        _fail("invalid_aggregation", "章节产物路径缺失。")
    relative = Path(value)
    if relative.is_absolute() or any(part in {".", ".."} for part in relative.parts):
        _fail("invalid_aggregation", "章节产物路径必须位于课程工作目录内。")
    root = work_dir.resolve()
    path = (work_dir / relative).resolve()
    if not path.is_relative_to(root):
        _fail("invalid_aggregation", "章节产物路径超出课程工作目录。")
    return path


def _section_summary(section: dict[str, Any]) -> dict[str, Any]:
    keys = ("section", "name", "order", "kind", "structural_target", "generation_target", "status", "caption_status")
    return {key: section[key] for key in keys}


def _expected_chapter_entry(snapshot: dict[str, Any], course_analysis: dict[str, Any],
                            chapter: dict[str, Any], chapter_order: int,
                            runtime_verticals: dict[str, dict[str, Any]]) -> tuple[dict[str, Any], dict[str, Any] | None]:
    studio = snapshot["studio"]
    chapter_id = chapter["id"]
    section_nodes = _ordered_children(studio, chapter_id, "sequential")
    classification_by_section = {item["section"]: item for item in course_analysis["sections"]}
    section_records = [
        _section_input(snapshot, studio, runtime_verticals, section, classification_by_section[section["id"]],
                       section_order, include_captions=True)
        for section_order, section in enumerate(section_nodes)
    ]
    special = _is_special_chapter(chapter["name"])
    if special:
        status = "excluded_special_chapter"
        for section in section_records:
            section["generation_target"] = False
            section["status"] = "excluded_special_chapter"
            section["captions"] = []
    elif any(section["generation_target"] for section in section_records):
        status = "scheduled"
    elif any(section["structural_target"] and section["status"] == "classification_unavailable"
             for section in section_records):
        status = "unclassified_target"
    elif any(section["structural_target"] and section["kind"] != "overview" for section in section_records):
        status = "target_source_unavailable"
    elif any(section["structural_target"] for section in section_records):
        status = "no_generation_target"
    else:
        status = "no_structural_target"
    entry: dict[str, Any] = {
        "chapter": chapter_id,
        "name": chapter["name"],
        "order": chapter_order,
        "status": status,
        "sections": [_section_summary(section) for section in section_records],
    }
    if status != "scheduled":
        return entry, None

    chapter_context = next(item for item in course_analysis["chapters"] if item["chapter"] == chapter_id)
    chapter_input = {
        "schema_version": 1,
        "source_fingerprint": snapshot["source_fingerprint"],
        "audience": {
            "type": course_analysis["audience"]["type"],
            "evidence_kind": course_analysis["audience"]["evidence_kind"],
        },
        "chapter": {
            "locator": chapter_id,
            "name": chapter["name"],
            "order": chapter_order,
            "goal": chapter_context["goal"],
            "conclusions": chapter_context.get("conclusions", []),
        },
        "sections": section_records,
    }
    input_fingerprint = _digest(chapter_input)
    directory_name = f"{_safe_component(chapter_id)}-{input_fingerprint[:12]}"
    chapter_dir = Path("chapters") / directory_name
    entry.update({
        "input_file": (chapter_dir / "chapter-input.json").as_posix(),
        "input_fingerprint": input_fingerprint,
        "result_file": (chapter_dir / "chapter-result.json").as_posix(),
        "report_file": (chapter_dir / "chapter-report.md").as_posix(),
    })
    return entry, chapter_input


def _validate_manifest(snapshot: dict[str, Any], course_analysis: dict[str, Any],
                       manifest: Any, work_dir: Path) -> list[tuple[dict[str, Any], dict[str, Any] | None]]:
    if (not isinstance(manifest, dict) or manifest.get("schema_version") != 1
            or manifest.get("artifact_owner") != "course-polish-coordinator"
            or manifest.get("source_fingerprint") != snapshot["source_fingerprint"]
            or manifest.get("max_concurrency") != 3):
        _fail("invalid_aggregation", "章节任务清单缺少所有者、版本或一致的课程来源指纹。")
    studio = snapshot["studio"]
    roots = [node for node in studio.values() if node.get("category") == "course" and node.get("parent") is None]
    if len(roots) != 1:
        _fail("structure_incomplete", "Studio 课程根节点无法确认。")
    chapters = _ordered_children(studio, roots[0]["id"], "chapter")
    entries = manifest.get("chapters")
    if not isinstance(entries, list) or len(entries) != len(chapters):
        _fail("invalid_aggregation", "章节任务清单没有覆盖 Studio 中的全部章节。")
    runtime_verticals = _runtime_verticals(snapshot["runtime"])
    expected: list[tuple[dict[str, Any], dict[str, Any] | None]] = []
    scheduled_ids = []
    input_paths = set()
    result_paths = set()
    report_paths = set()
    for order, chapter in enumerate(chapters):
        expected_entry, chapter_input = _expected_chapter_entry(
            snapshot, course_analysis, chapter, order, runtime_verticals,
        )
        entry = entries[order]
        if not isinstance(entry, dict):
            _fail("invalid_aggregation", "章节任务清单中的章节记录无效。")
        for key in ("chapter", "name", "order", "status", "sections"):
            if entry.get(key) != expected_entry[key]:
                _fail("invalid_aggregation", "章节覆盖记录与当前课程结构或预分析不一致。")
        if chapter_input is None:
            if any(key in entry for key in ("input_file", "result_file", "report_file", "input_fingerprint")):
                _fail("invalid_aggregation", "无需生成的章节不能带有生成任务产物。")
        else:
            for key in ("input_file", "result_file", "report_file"):
                if entry.get(key) != expected_entry[key]:
                    _fail("invalid_aggregation", "章节产物路径与章节归属不一致。")
            input_fingerprint = _digest(chapter_input)
            if entry.get("input_fingerprint") != input_fingerprint:
                _fail("invalid_aggregation", "章节输入指纹与当前来源不一致。")
            input_path = _safe_artifact_path(work_dir, entry["input_file"])
            result_path = _safe_artifact_path(work_dir, entry["result_file"])
            report_path = _safe_artifact_path(work_dir, entry["report_file"])
            if input_path in input_paths or result_path in result_paths or report_path in report_paths:
                _fail("invalid_aggregation", "多个章节不能共用输入、结果或报告文件。")
            input_paths.add(input_path)
            result_paths.add(result_path)
            report_paths.add(report_path)
            saved_input = _read_json(input_path, "invalid_aggregation", "章节专属输入文件不可读取。")
            if saved_input != chapter_input:
                _fail("invalid_aggregation", "章节输入已变化，不能汇总过期或混入其他章节的内容。")
            scheduled_ids.append(chapter["id"])
        expected.append((expected_entry, chapter_input))

    batches = manifest.get("batches")
    if (not isinstance(batches, list)
            or any(not isinstance(batch, list) or not batch or len(batch) > 3 for batch in batches)
            or [chapter_id for batch in batches for chapter_id in batch] != scheduled_ids):
        _fail("invalid_aggregation", "章节调度批次必须按课程顺序覆盖每个任务且不超过三路并发。")
    return expected


def _chapter_section_states(result: dict[str, Any], chapter_input: dict[str, Any],
                            chapter_id: str) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]], str | None]:
    output_sections = result.get("sections")
    interactions = result.get("interactions")
    if not isinstance(output_sections, list) or not isinstance(interactions, list):
        return {}, {}, "chapter_result_missing_sections_or_interactions"
    expected_sections = {section["section"]: section for section in chapter_input["sections"]}
    output_ids = [item.get("section") if isinstance(item, dict) else None for item in output_sections]
    if (len(output_ids) != len(set(output_ids)) or set(output_ids) != set(expected_sections)):
        return {}, {}, "chapter_section_coverage_mismatch"
    states: dict[str, dict[str, Any]] = {}
    referenced_ids: list[str] = []
    for output in output_sections:
        section_id = output["section"]
        expected = expected_sections[section_id]
        status = output.get("status")
        ids = output.get("interaction_ids")
        reason = output.get("reason")
        if not isinstance(ids, list) or any(not isinstance(item, str) or not item for item in ids):
            return {}, {}, "invalid_section_interaction_ids"
        if status == "designed":
            if not expected["generation_target"] or len(ids) != 1:
                return {}, {}, "interaction_assigned_to_ineligible_section"
        elif status == "skipped":
            if ids or not isinstance(reason, str) or not reason.strip():
                return {}, {}, "skipped_section_requires_reason"
            if not expected["structural_target"]:
                return {}, {}, "non_target_section_reported_as_target_skip"
        elif status == "failed":
            if ids or not expected["structural_target"] or not isinstance(reason, str) or not reason.strip():
                return {}, {}, "failed_section_requires_target_and_reason"
        elif status == "not_target":
            if ids or (expected["structural_target"] and expected["kind"] != "overview"):
                return {}, {}, "structural_target_reported_as_no_demand"
        else:
            return {}, {}, "unknown_chapter_section_status"
        if expected["generation_target"] and status not in {"designed", "failed", "skipped"}:
            return {}, {}, "generation_target_status_missing"
        referenced_ids.extend(ids)
        states[section_id] = {"section": section_id, "status": status,
                              "reason": reason if isinstance(reason, str) else "",
                              "interaction_ids": ids}

    interaction_ids = [item.get("id") if isinstance(item, dict) else None for item in interactions]
    if (len(interaction_ids) != len(set(interaction_ids))
            or any(not isinstance(item_id, str) or not item_id for item_id in interaction_ids)
            or set(interaction_ids) != set(referenced_ids)):
        return {}, {}, "chapter_interaction_ids_mismatch"
    section_by_id = expected_sections
    interaction_by_id = {}
    per_section_count: dict[str, int] = {}
    for item in interactions:
        item_id = item["id"]
        section_id = item.get("section")
        section = section_by_id.get(section_id)
        if (section is None or not section["generation_target"]
                or item.get("vertical") != section.get("training_unit")
                or item.get("type") not in {"survey", "voting", "discussion", "word_cloud", "debate"}
                or item_id.startswith("__post_quiz__:")):
            return {}, {}, "interaction_owner_or_target_mismatch"
        if item.get("type") == "discussion" and not str(item.get("title", "")).startswith("【讨论广场】"):
            return {}, {}, "discussion_title_must_use_current_label"
        per_section_count[section_id] = per_section_count.get(section_id, 0) + 1
        if per_section_count[section_id] > 1:
            return {}, {}, "multiple_interactions_for_section"
        interaction_by_id[item_id] = item
    if any(states[section_id]["status"] == "designed" and per_section_count.get(section_id) != 1
           for section_id in states):
        return {}, {}, "designed_section_interaction_missing"

    interaction_types = [item["type"] for item in interactions]
    discussion_count = interaction_types.count("discussion")
    high_input_count = sum(item_type in {"discussion", "debate"} for item_type in interaction_types)
    result_status = result.get("status")
    if result_status not in {"complete", "partial", "failed"}:
        return {}, {}, "unknown_chapter_result_status"
    if result_status == "complete":
        ready_sections = [section for section in chapter_input["sections"] if section["generation_target"]]
        if (any(states[section["section"]]["status"] != "designed" for section in ready_sections)
                or discussion_count != 1 or high_input_count > 2):
            return {}, {}, "complete_chapter_failed_quantity_or_coverage_check"
    elif result_status == "partial":
        if not isinstance(result.get("reason"), str) or not result["reason"].strip():
            return {}, {}, "partial_chapter_requires_reason"
        if discussion_count > 1 or high_input_count > 2:
            return {}, {}, "partial_chapter_failed_quantity_check"
    elif interactions:
        return {}, {}, "failed_chapter_must_not_return_executable_interactions"
    elif not isinstance(result.get("reason"), str) or not result["reason"].strip():
        return {}, {}, "failed_chapter_requires_reason"
    return states, interaction_by_id, None


def _previous_owned_plan(work_dir: Path) -> None:
    path = work_dir / "proposed-plan.json"
    if not path.is_file():
        return
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if isinstance(value, dict) and value.get("artifact_owner") == "course-polish-coordinator":
        path.unlink()


def aggregate_chapter_results(work_dir: Path) -> dict[str, Any]:
    """Validate isolated chapter results and combine them into a full-course plan."""
    work_dir = Path(work_dir)
    snapshot = _read_json(work_dir / "analysis-input.json", "invalid_snapshot", "本地课程快照不可读取。")
    studio, _ = _validate_snapshot(snapshot)
    preanalysis = _read_json(work_dir / "preanalysis.json", "invalid_preanalysis", "整课预分析文件不可读取。")
    course_analysis = _validate_preanalysis(snapshot, preanalysis, studio)
    diagnostic_path = work_dir / "course-diagnostic.md"
    try:
        course_diagnostic = diagnostic_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise WorkflowError("invalid_preanalysis", "整课诊断报告不可读取。") from exc
    if not course_diagnostic.strip():
        raise WorkflowError("invalid_preanalysis", "整课诊断报告不能为空。")
    manifest = _read_json(work_dir / "chapter-jobs.json", "invalid_aggregation", "章节任务清单不可读取。")
    expected_chapters = _validate_manifest(snapshot, course_analysis, manifest, work_dir)
    _previous_owned_plan(work_dir)

    outcomes = []
    collected: list[tuple[int, int, str, dict[str, Any]]] = []
    incomplete = False
    limited = False
    importance = {"body": "普通", "overview": "概述", "unknown": "其他"}
    final_sections = [
        {**section, "importance": section.get("importance", importance[section["kind"]])}
        for section in course_analysis["sections"]
    ]
    legacy_course_analysis = {
        "facts": course_analysis["facts"],
        "inferences": course_analysis["inferences"],
        "sections": final_sections,
    }
    for expected_entry, chapter_input in expected_chapters:
        chapter_id = expected_entry["chapter"]
        chapter_status = expected_entry["status"]
        section_results = []
        result_text = None
        interactions: dict[str, dict[str, Any]] = {}
        if chapter_status == "excluded_special_chapter":
            status, reason = "skipped", "special_chapter"
        elif chapter_status in {"no_structural_target", "no_generation_target"}:
            status, reason = "skipped", "no_same_section_unit_pair"
        elif chapter_status == "unclassified_target":
            status, reason = "unclassified", "section_classification_unavailable"
            limited = True
        elif chapter_status == "target_source_unavailable":
            status, reason = "source_unavailable", "no_target_section_has_confirmed_captions"
            limited = True
        else:
            job = next(entry for entry in manifest["chapters"] if entry["chapter"] == chapter_id)
            result_path = _safe_artifact_path(work_dir, job["result_file"])
            report_path = _safe_artifact_path(work_dir, job["report_file"])
            if not result_path.is_file():
                status, reason = "missing", "chapter_result_missing"
                incomplete = True
            else:
                try:
                    result = json.loads(result_path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    result = None
                if not isinstance(result, dict):
                    status, reason = "failed", "chapter_result_unreadable"
                    incomplete = True
                elif result.get("chapter") != chapter_id:
                    status, reason = "wrong_owner", "chapter_result_owner_mismatch"
                    incomplete = True
                elif (result.get("source_fingerprint") != snapshot["source_fingerprint"]
                      or result.get("input_fingerprint") != job["input_fingerprint"]):
                    status, reason = "stale", "chapter_result_fingerprint_mismatch"
                    incomplete = True
                elif not report_path.is_file():
                    status, reason = "failed", "chapter_report_missing"
                    incomplete = True
                else:
                    try:
                        result_text = report_path.read_text(encoding="utf-8")
                    except OSError:
                        result_text = ""
                    if not result_text.strip():
                        status, reason = "failed", "chapter_report_empty"
                        incomplete = True
                    else:
                        states, interactions, validation_error = _chapter_section_states(result, chapter_input, chapter_id)
                        if validation_error:
                            status, reason = "invalid", validation_error
                            incomplete = True
                        else:
                            section_results = list(states.values())
                            result_status = result["status"]
                            if result_status == "failed":
                                status = "failed"
                                reason = result["reason"]
                                incomplete = True
                            else:
                                candidate_plan = {
                                    "source_fingerprint": snapshot["source_fingerprint"],
                                    "course_analysis": legacy_course_analysis,
                                    "interactions": list(interactions.values()),
                                }
                                try:
                                    _plan(snapshot, candidate_plan)
                                except (WorkflowError, KeyError, TypeError):
                                    status, reason = "invalid_plan", "chapter_plan_failed_local_validation"
                                    incomplete = True
                                    for section in section_results:
                                        if section["status"] == "designed":
                                            section["status"] = "invalid_plan"
                                            section["reason"] = reason
                                else:
                                    blocked = [section for section in chapter_input["sections"]
                                               if section["structural_target"] and section["kind"] != "overview"
                                               and not section["generation_target"]]
                                    if result_status == "partial":
                                        status = "partial"
                                        reason = result.get("reason") or "chapter_result_partial"
                                        incomplete = True
                                    else:
                                        status = "partial" if blocked else "complete"
                                        reason = "target_section_unavailable" if blocked else ""
                                    limited = limited or bool(blocked)
                                    section_order = {section["section"]: index
                                                     for index, section in enumerate(chapter_input["sections"])}
                                    for item_id, item in interactions.items():
                                        collected.append((expected_entry["order"], section_order[item["section"]], item_id, item))
        if chapter_status != "scheduled":
            section_results = [
                {"section": section["section"], "status": section["status"],
                 "reason": section["caption_status"] if section["status"] not in {"overview", "no_structural_pair", "excluded_special_chapter"} else ""}
                for section in expected_entry["sections"]
            ]
        elif status in {"missing", "wrong_owner", "stale", "failed", "invalid", "invalid_plan"} and not section_results:
            section_results = []
            for section in expected_entry["sections"]:
                if section["generation_target"]:
                    section_results.append({"section": section["section"],
                                            "status": "result_unavailable", "reason": reason})
                elif section["structural_target"]:
                    section_results.append({"section": section["section"], "status": section["status"],
                                            "reason": section["caption_status"]})
                else:
                    section_results.append({"section": section["section"], "status": section["status"],
                                            "reason": ""})
        outcomes.append({
            "chapter": chapter_id,
            "name": expected_entry["name"],
            "order": expected_entry["order"],
            "artifact_owner": f"chapter-agent:{chapter_id}" if chapter_status == "scheduled" else "course-polish-coordinator",
            "status": status,
            "reason": reason,
            "source_fingerprint": snapshot["source_fingerprint"],
            "input_fingerprint": expected_entry.get("input_fingerprint"),
            "sections": section_results,
            "report_file": expected_entry.get("report_file"),
            "report_text": result_text,
        })

    seen_ids: dict[str, list[int]] = {}
    for chapter_order, _, item_id, _ in collected:
        seen_ids.setdefault(item_id, []).append(chapter_order)
    duplicates = {item_id for item_id, owners in seen_ids.items() if len(owners) > 1}
    if duplicates:
        incomplete = True
        duplicate_orders = set()
        for item_id in duplicates:
            duplicate_orders.update(seen_ids[item_id])
        for outcome in outcomes:
            if outcome["order"] in duplicate_orders:
                outcome["status"] = "duplicate_interaction_id"
                outcome["reason"] = "course_interaction_id_not_unique"
                for section in outcome["sections"]:
                    if any(item_id in duplicates for item_id in section.get("interaction_ids", [])):
                        section["status"] = "duplicate_interaction_id"
                        section["reason"] = "course_interaction_id_not_unique"
        collected = [item for item in collected if item[0] not in duplicate_orders]

    ordered_interactions = [item for _, _, _, item in sorted(collected, key=lambda value: (value[0], value[1]))]
    statuses = []
    for outcome in outcomes:
        for section in outcome["sections"]:
            statuses.append({"chapter": outcome["chapter"], **section})
    overall_status = "partial" if incomplete or limited else "complete"
    plan = {
        "artifact_owner": "course-polish-coordinator",
        "analysis_status": overall_status,
        "source_fingerprint": snapshot["source_fingerprint"],
        "caption_fingerprint": _gallery_caption_fingerprint(snapshot["runtime"]),
        "section_statuses": statuses,
        "course_analysis": {
            **legacy_course_analysis,
            "audience": course_analysis["audience"],
            "chapters": course_analysis["chapters"],
        },
        "interactions": ordered_interactions,
    }
    plan_file = None
    plan_error = None
    if ordered_interactions:
        try:
            _plan(snapshot, plan)
            _atomic_json(work_dir / "proposed-plan.json", plan)
            plan_file = "proposed-plan.json"
        except (WorkflowError, KeyError, TypeError) as exc:
            overall_status = "failed"
            plan = None
            plan_file = None
            plan_error = exc.message if isinstance(exc, WorkflowError) else "aggregated_plan_invalid"
            for outcome in outcomes:
                if outcome["status"] in {"complete", "partial"}:
                    outcome["status"] = "invalid_plan"
                    outcome["reason"] = plan_error

    report_parts = ["# 课程互动方案汇总", "## 整课诊断", course_diagnostic.strip(), "## 章节结果"]
    for outcome in outcomes:
        report_parts.append(f"### {outcome['name']} ({outcome['chapter']})")
        report_parts.append(f"状态：{outcome['status']}。{outcome['reason']}")
        for section in outcome["sections"]:
            report_parts.append(
                f"- {section['section']}: {section.get('status', 'unknown')}"
                + (f" — {section['reason']}" if section.get("reason") else "")
            )
        if outcome["report_text"]:
            report_parts.extend(["", outcome["report_text"].strip()])
    if plan_error:
        report_parts.extend(["## 方案校验", f"聚合方案未通过本地校验：{plan_error}"])
    if plan_file:
        report_parts.extend(["## 汇总方案", f"方案已通过本地结构校验（聚合状态：{overall_status}），只包含已绑定并通过检查的章节互动：`{plan_file}`"])
    elif not plan_error:
        report_parts.extend(["## 汇总方案", "没有可通过来源、章节归属和结果状态核验的互动，因此未生成 `proposed-plan.json`。"])
    else:
        report_parts.extend(["## 汇总方案", "章节结果缺失、失败、过期或无效；未生成可执行课程方案。"])
    report_path = work_dir / "design-report.md"
    report_path.write_text("\n\n".join(report_parts) + "\n", encoding="utf-8")
    summary = {
        "status": overall_status,
        "artifact_owner": "course-polish-coordinator",
        "source_fingerprint": snapshot["source_fingerprint"],
        "chapter_count": len(outcomes),
        "interaction_count": len(ordered_interactions) if plan_file else 0,
        "failed_chapter_count": sum(outcome["status"] in {"missing", "wrong_owner", "stale", "failed", "invalid", "invalid_plan", "duplicate_interaction_id"}
                                    for outcome in outcomes),
        "partial_chapter_count": sum(outcome["status"] in {"partial", "unclassified", "source_unavailable"}
                                      for outcome in outcomes),
        "chapters": [{key: value for key, value in outcome.items() if key != "report_text"}
                     for outcome in outcomes],
        "plan_file": plan_file,
        "report_file": "design-report.md",
        "aggregation_file": "aggregation.json",
    }
    _atomic_json(work_dir / "aggregation.json", summary)
    return summary
