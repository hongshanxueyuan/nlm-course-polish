from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import tempfile
import time
from html import escape
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, TypedDict
from urllib.parse import unquote, urlsplit, urlunsplit


COURSE_RE = re.compile(r"^course-v1:([A-Za-z0-9._-]+)\+([A-Za-z0-9._-]+)\+([A-Za-z0-9._-]+)$")
BLOCK_RE = re.compile(r"^block-v1:([A-Za-z0-9._-]+)\+([A-Za-z0-9._-]+)\+([A-Za-z0-9._-]+)\+type@([A-Za-z0-9_-]+)\+block@([A-Za-z0-9._-]+)$")
INTERACTIONS = {"poll", "survey", "discussion", "word_cloud", "debate"}
# Course satisfaction is a learner input activity, though it is not an interaction
# type the planner may create. A post-quiz survey already occupies that activity slot.
POST_QUIZ_INTERACTIONS = INTERACTIONS | {"course_satisfaction"}
INVENTORY_TYPES = INTERACTIONS | {"course_satisfaction"}
POST_QUIZ_OPERATION_PREFIX = "__post_quiz__:"


class CourseIdentity(TypedDict):
    course_id: str
    tenant: str
    studio_base: str
    lms_base: str


class WorkflowError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _base(scheme: str, host: str, port: int | None) -> str:
    default = (scheme == "https" and port == 443) or (scheme == "http" and port == 80)
    return urlunsplit((scheme, host + (f":{port}" if port and not default else ""), "", "", ""))


def course_identity(url: str) -> CourseIdentity:
    parsed = urlsplit(url)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise WorkflowError("invalid_course", "课程地址无效，或包含不允许的凭据。")
    try:
        port = parsed.port
    except ValueError as exc:
        raise WorkflowError("invalid_course", "课程地址的端口无效。") from exc
    host = parsed.hostname.lower().rstrip(".")
    if host.startswith("studio."):
        suffix = host[len("studio."):]
    elif host.startswith("courses."):
        suffix = host[len("courses."):]
    else:
        raise WorkflowError("invalid_course", "课程地址必须使用可识别的 Studio 或 LMS 域名。")
    if not suffix.endswith("firacademy.com") or suffix not in {"firacademy.com"} and not suffix.endswith(".firacademy.com"):
        raise WorkflowError("invalid_course", "课程域名未配置可核验的租户。")
    tenant = "fira" if suffix == "firacademy.com" else suffix.split(".")[0]
    tenant = {"anker-in": "anker", "manbang": "manb"}.get(tenant, tenant)
    match = re.fullmatch(r"ent(\d{1,2})", tenant)
    if match and 1 <= int(match.group(1)) <= 26:
        tenant = "ent" + chr(ord("a") + int(match.group(1)) - 1)
    segments = [unquote(s) for s in parsed.path.split("/") if s]
    course_ids = [s for s in segments if COURSE_RE.fullmatch(s)]
    for segment in segments:
        m = BLOCK_RE.fullmatch(segment)
        if m:
            course_ids.append("course-v1:" + "+".join(m.groups()[:3]))
    if len(set(course_ids)) != 1:
        raise WorkflowError("invalid_course", "课程地址必须包含唯一完整的 course key。")
    return {"course_id": course_ids[0], "tenant": tenant,
            "studio_base": _base(parsed.scheme, "studio." + suffix, port),
            "lms_base": _base(parsed.scheme, "courses." + suffix, port)}


def _canonical_base(value: str) -> str:
    parsed = urlsplit(value)
    try:
        port = parsed.port
    except ValueError as exc:
        raise WorkflowError("tenant_mismatch", "MCP 返回的 LMS 地址无效。") from exc
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
        raise WorkflowError("tenant_mismatch", "MCP 返回的 LMS 地址无效。")
    return _base(parsed.scheme, parsed.hostname.lower().rstrip("."), port)


def _json_value(value: Any) -> Any:
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


def _atomic_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix="." + path.name + ".", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            json.dump(data, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        for attempt in range(4):
            try:
                os.replace(name, path)
                break
            except PermissionError:
                if attempt == 3:
                    raise
                time.sleep(0.05)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def _load_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise WorkflowError("invalid_checkpoint", "本地运行记录无法读取，不能安全续跑。") from exc


def _course_dir(root: Path, identity: CourseIdentity) -> Path:
    base = root / "course-polish" / identity["tenant"]
    old_name = identity["course_id"].replace(":", "_").replace("+", "_")
    legacy = base / old_name
    environment = urlsplit(identity["studio_base"]).netloc.replace(":", "~")
    name = "".join("~0" if char == ":" else "~" + char.lower() if "A" <= char <= "Z" else char
                   for char in identity["course_id"])
    current = base / environment / name
    if legacy.is_dir():
        evidence = _load_json(legacy / "analysis-input.json", None)
        old_identity = evidence.get("identity") if isinstance(evidence, dict) else None
        has_actions = (legacy / "actions.json").exists()
        if old_identity == identity:
            if any((current / name).exists() for name in ("actions.json", "plan.json")):
                raise WorkflowError("invalid_checkpoint", "新旧目录均有运行记录，无法安全选择续跑位置。")
            return legacy
        if old_identity is None and has_actions:
            raise WorkflowError("invalid_checkpoint", "旧运行记录缺少课程环境身份，无法安全续跑。")
    return current


def _children(node: dict[str, Any], *, publication: bool = False) -> list[dict[str, Any]]:
    if "has_children" in node and type(node["has_children"]) is not bool:
        raise WorkflowError("structure_incomplete", "Studio 课程结构的子组件标志无效。")
    if "child_info" in node:
        info = node["child_info"]
        if not isinstance(info, dict) or "children" not in info:
            raise WorkflowError("structure_incomplete", "Studio 课程结构的子组件列表无效。")
        children = info["children"]
    elif "children" in node:
        children = node["children"]
    else:
        if publication and node.get("category") == "vertical":
            return []
        if node.get("category") in {"course", "chapter", "sequential", "vertical"} and node.get("has_children") is not True:
            raise WorkflowError("structure_incomplete", "Studio 课程结构的空容器无法确认。")
        # Studio concise outlines omit child_info for containers whose child list is empty.
        return []
    if not isinstance(children, list) or any(not isinstance(c, dict) for c in children):
        raise WorkflowError("structure_incomplete", "Studio 课程结构的子组件列表无效。")
    if children and node.get("has_children") is False:
        raise WorkflowError("structure_incomplete", "Studio 课程结构的子组件标志与列表不一致。")
    return children


def _index_tree(tree: Any, course_id: str, *, publication: bool = False) -> dict[str, dict[str, Any]]:
    if not isinstance(tree, dict):
        raise WorkflowError("structure_incomplete", "Studio 课程结构不可读取。")
    index = {}
    expected_parts = COURSE_RE.fullmatch(course_id).groups()

    def visit(node: dict[str, Any], parent: str | None) -> None:
        locator = node.get("id") or node.get("locator") or node.get("block_location")
        match = BLOCK_RE.fullmatch(locator or "")
        category = str(node.get("category") or "").lower()
        if not match or match.groups()[:3] != expected_parts or match.group(4) != category or locator in index:
            raise WorkflowError("structure_incomplete", "Studio 组件定位无效、重复或不属于目标课程。")
        children = _children(node, publication=publication)
        children_known = ("child_info" in node or "children" in node or node.get("has_children") is False)
        index[locator] = {"id": locator, "parent": parent, "category": category,
                          "name": str(node.get("display_name") or node.get("name") or ""),
                          "children": [c.get("id") or c.get("locator") or c.get("block_location") for c in children],
                          "children_known": children_known,
                          "published": node.get("published"), "has_changes": node.get("has_changes")}
        for child in children:
            visit(child, locator)

    visit(tree, None)
    roots = [node for node in index.values() if node["parent"] is None]
    if len(roots) != 1 or roots[0]["category"] != "course":
        raise WorkflowError("structure_incomplete", "Studio 课程根节点无法确认。")
    return index


def _verify_mcp(identity: CourseIdentity, base: Any, runtime: Any,
                studio_index: dict[str, dict[str, Any]], *, allow_source_gaps: bool = False
                ) -> list[dict[str, str]]:
    base = _json_value(base)
    if isinstance(base, dict):
        base = base.get("lms_base") or base.get("result")
    if not isinstance(base, str) or _canonical_base(base) != identity["lms_base"]:
        raise WorkflowError("tenant_mismatch", "课程 MCP 的实际 LMS 环境与目标课程不一致。")
    if not isinstance(runtime, dict) or runtime.get("course_id") != identity["course_id"]:
        raise WorkflowError("source_mismatch", "实时课程内容与目标 course key 不一致。")
    studio_roots = [n for n in studio_index.values() if n["category"] == "course"]
    if len(studio_roots) != 1:
        raise WorkflowError("structure_incomplete", "Studio 课程根节点无法确认。")

    def match(node: Any, category: str, parent: str) -> str:
        if not isinstance(node, dict):
            raise WorkflowError("source_mismatch", "实时课程结构不完整。")
        locator = node.get("block_location")
        current = studio_index.get(locator)
        if not current or current["parent"] != parent or current["category"] != category:
            raise WorkflowError("source_mismatch", "实时课程容器与 Studio 的定位或父级不一致。")
        return locator

    chapters = runtime.get("chapters")
    if not isinstance(chapters, list):
        raise WorkflowError("source_mismatch", "实时课程讲解不完整。")
    root = studio_roots[0]["id"]
    runtime_verticals = set()
    runtime_distinct_text_counts = {}
    runtime_sections = set()
    source_gaps: dict[tuple[str, str | None], dict[str, str]] = {}

    def note_gap(section: str, vertical: str | None, reason: str) -> None:
        source_gaps[(section, vertical)] = {"section": section, "vertical": vertical, "reason": reason}

    def teaching_units(section: str) -> list[str]:
        return [node["id"] for node in studio_index.values()
                if node["category"] == "vertical" and node["parent"] == section
                and node["name"].strip() == "赋能内容"]

    for chapter in chapters:
        chapter_id = match(chapter, "chapter", root)
        if not isinstance(chapter.get("sections"), list):
            if allow_source_gaps:
                for section in studio_index[chapter_id]["children"]:
                    if studio_index[section]["category"] == "sequential" and teaching_units(section):
                        note_gap(section, None, "runtime_section_list_unavailable")
                continue
            raise WorkflowError("source_mismatch", "实时课程节结构不完整。")
        for section in chapter["sections"]:
            section_id = match(section, "sequential", chapter_id)
            runtime_sections.add(section_id)
            if not isinstance(section.get("verticals"), list):
                if allow_source_gaps:
                    for locator in teaching_units(section_id):
                        note_gap(section_id, locator, "runtime_vertical_list_unavailable")
                    continue
                raise WorkflowError("source_mismatch", "实时课程单元结构不完整。")
            for vertical in section["verticals"]:
                vertical_id = match(vertical, "vertical", section_id)
                if vertical_id in runtime_verticals:
                    raise WorkflowError("source_mismatch", "实时课程单元定位重复。")
                runtime_verticals.add(vertical_id)
                if not isinstance(vertical.get("blocks"), list):
                    if allow_source_gaps:
                        runtime_distinct_text_counts[vertical_id] = None
                        if studio_index[vertical_id]["name"].strip() == "赋能内容":
                            note_gap(section_id, vertical_id, "runtime_teaching_blocks_unavailable")
                        continue
                    raise WorkflowError("source_mismatch", "实时课程讲解内容不完整。")
                texts = {" ".join(block["text"].split()) for block in vertical["blocks"]
                         if isinstance(block, dict) and block.get("category") in (None, "html", "imagesgallery")
                         and isinstance(block.get("text"), str) and block["text"].strip()}
                runtime_distinct_text_counts[vertical_id] = len(texts)
    teaching = {node["id"] for node in studio_index.values()
                if node["category"] == "vertical" and node["name"].strip() == "赋能内容"}
    for locator in teaching:
        section_id = studio_index[locator]["parent"]
        if locator not in runtime_verticals or runtime_distinct_text_counts.get(locator) is None:
            if allow_source_gaps:
                note_gap(section_id, locator,
                         "runtime_teaching_unit_missing" if locator not in runtime_verticals
                         else "runtime_teaching_blocks_unavailable")
                continue
            raise WorkflowError("source_mismatch", "实时课程内容缺少 Studio 中的赋能内容单元。")
        if sum(studio_index[other]["parent"] == section_id for other in teaching) != 1:
            continue
        children = [studio_index[child] for child in studio_index[locator]["children"]]
        text_components = [child for child in children if child["category"] in {"html", "imagesgallery"}]
        lecture_components = [child for child in text_components if child["name"].strip() != "本节要点"]
        required = len(lecture_components) + int(len(lecture_components) != len(text_components))
        if not lecture_components or runtime_distinct_text_counts[locator] < required:
            if allow_source_gaps:
                note_gap(section_id, locator, "runtime_teaching_content_incomplete")
                continue
            raise WorkflowError("source_mismatch", "实时讲解缺失或无法覆盖 Studio 中的教学内容。")
    if allow_source_gaps:
        studio_sections = {node["id"] for node in studio_index.values()
                           if node["category"] == "sequential"}
        for section in studio_sections - runtime_sections:
            for locator in teaching_units(section):
                note_gap(section, locator, "runtime_section_missing")
    elif source_gaps:
        raise WorkflowError("source_mismatch", "实时课程教学来源不完整。")
    return list(source_gaps.values())


def _fingerprint(stable: dict[str, Any], records: dict[str, Any], uncertain: set[str]) -> str:
    index = copy.deepcopy(stable["studio"])
    owned = {record.get("locator") for record in records.values()
             if isinstance(record, dict) and record.get("status") in {"created", "configured"}
             and isinstance(record.get("locator"), str)} | uncertain

    inventory = copy.deepcopy(stable["inventory"])
    inventory_ids = {item["id"] for item in inventory}
    for key, record in records.items():
        if (not key.startswith(POST_QUIZ_OPERATION_PREFIX) or not isinstance(record, dict)
                or record.get("status") not in {"deleting", "deleted", "complete"}):
            continue
        vertical = index.get(record.get("vertical"))
        before = record.get("before_children")
        targets = _post_quiz_target_records(record)
        target_ids = [target.get("locator") for target in targets]
        if (not vertical or not isinstance(before, list)
                or any(not isinstance(target, str) or target not in before for target in target_ids)):
            continue
        children = [child for child in vertical["children"] if child not in owned]
        missing = [child for child in before if child not in children]
        if (any(child not in target_ids for child in missing)
                or any(child not in before for child in children)
                or children != [child for child in before if child in children]):
            continue
        target_by_id = {target["locator"]: target for target in targets}
        restorable = True
        for target in targets:
            locator = target["locator"]
            target_node = target.get("target_node")
            if locator not in missing:
                continue
            if not isinstance(target_node, dict) or target_node.get("id") != locator:
                restorable = False
                break
            index[locator] = copy.deepcopy(target_node)
            saved = target.get("target_inventory")
            if isinstance(saved, dict) and locator not in inventory_ids:
                inventory.append(copy.deepcopy(saved))
                inventory_ids.add(locator)
        if restorable:
            vertical["children"] = list(before)

    structure = {}
    for locator, node in index.items():
        if locator in owned:
            continue
        children = [child for child in node["children"] if child not in owned]
        structure[locator] = {key: node[key] for key in ("id", "parent", "category", "name")}
        structure[locator]["children"] = children
    runtime = copy.deepcopy(stable["runtime"])
    for chapter in runtime["chapters"]:
        if not isinstance(chapter, dict) or not isinstance(chapter.get("sections"), list):
            continue
        for section in chapter["sections"]:
            if not isinstance(section, dict) or not isinstance(section.get("verticals"), list):
                continue
            for vertical in section["verticals"]:
                if isinstance(vertical, dict) and isinstance(vertical.get("blocks"), list):
                    vertical["blocks"] = sorted(vertical["blocks"], key=lambda block: json.dumps(block, ensure_ascii=False, sort_keys=True))
    saved_inventory = []
    for item in inventory:
        if item["id"] not in owned:
            saved = item["saved"]
            saved_inventory.append({"id": item["id"], "data": saved.get("data"), "metadata": saved.get("metadata")})
    data = {"identity": stable["identity"], "studio": structure, "runtime": runtime,
            "inventory": sorted(saved_inventory, key=lambda item: item["id"])}
    return hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def _collect(identity: CourseIdentity, mcp: Any, studio: Any, records: dict[str, Any],
             previous_plan: Any, records_path: Path, *, allow_source_gaps: bool = False) -> dict[str, Any]:
    course_id, tenant = identity["course_id"], identity["tenant"]
    index = _index_tree(studio.get_course_structure(course_id), course_id)
    base = mcp.get_lms_base(tenant)
    runtime = _json_value(mcp.get_runtime_course_content(tenant, course_id))
    source_gaps = _verify_mcp(identity, base, runtime, index, allow_source_gaps=allow_source_gaps)

    training = [node for node in index.values()
                if node["category"] == "vertical" and node["name"].strip() == "在线训战"]
    runtime = copy.deepcopy(runtime)
    for chapter in runtime["chapters"]:
        if not isinstance(chapter, dict) or not isinstance(chapter.get("sections"), list):
            continue
        for section in chapter["sections"]:
            if not isinstance(section, dict) or not isinstance(section.get("verticals"), list):
                continue
            for vertical in section["verticals"]:
                if not isinstance(vertical, dict) or not isinstance(vertical.get("blocks"), list):
                    continue
                vertical["blocks"] = [block for block in vertical["blocks"]
                                      if isinstance(block, dict)
                                      and block.get("category") in (None, "html", "imagesgallery")]
    uncertain = _adopt_completed_creations(index, studio, records, previous_plan, records_path)
    inventory = []
    for block in index.values():
        if block["category"] not in INVENTORY_TYPES:
            continue
        try:
            saved = studio.get_block(block["id"])
        except Exception as exc:
            saved = {"unconfirmed": True,
                     "error": exc.code if isinstance(exc, WorkflowError) else "studio_error"}
        inventory.append({**block, "saved": saved})

    stable = {"identity": identity, "studio": index, "runtime": runtime,
              "training": training, "inventory": inventory, "source_gaps": source_gaps}
    return {**stable, "source_fingerprint": _fingerprint(stable, records, uncertain)}

def _gallery_caption_fingerprint(runtime: Any) -> str:
    sequences: list[dict[str, Any]] = []
    chapters = runtime.get("chapters") if isinstance(runtime, dict) else None
    if isinstance(chapters, list):
        for chapter in chapters:
            if not isinstance(chapter, dict) or not isinstance(chapter.get("sections"), list):
                continue
            chapter_id = chapter.get("block_location")
            for section in chapter["sections"]:
                if not isinstance(section, dict) or not isinstance(section.get("verticals"), list):
                    continue
                section_id = section.get("block_location")
                for vertical in section["verticals"]:
                    if not isinstance(vertical, dict) or not isinstance(vertical.get("blocks"), list):
                        continue
                    vertical_id = vertical.get("block_location")
                    captions = [
                        {"order": order, "text": block.get("text")}
                        for order, block in enumerate(vertical["blocks"])
                        if isinstance(block, dict) and block.get("category") == "imagesgallery"
                    ]
                    if captions:
                        sequences.append({
                            "chapter": chapter_id,
                            "section": section_id,
                            "vertical": vertical_id,
                            "captions": captions,
                        })
    sequences.sort(key=lambda item: tuple(str(item.get(key) or "") for key in ("chapter", "section", "vertical")))
    payload = json.dumps(sequences, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


_AGGREGATE_SECTION_STATUSES = {
    "designed", "skipped", "failed", "not_target", "overview", "no_structural_pair",
    "classification_unavailable", "ambiguous_enabling_unit", "ambiguous_training_unit", "ready",
    "gallery_missing", "gallery_caption_empty_or_unreadable", "excluded_special_chapter",
    "result_unavailable", "invalid_plan", "duplicate_interaction_id",
}
# These unresolved states require a partial plan and are safe no-interaction states for source gaps.
_PARTIAL_SECTION_STATUSES = {
    "skipped", "failed", "classification_unavailable", "ambiguous_enabling_unit",
    "ambiguous_training_unit", "gallery_missing", "gallery_caption_empty_or_unreadable",
    "result_unavailable", "invalid_plan", "duplicate_interaction_id",
}


def _aggregate_section_statuses(analysis: dict[str, Any], plan: Any) -> dict[str, dict[str, Any]] | None:
    if not isinstance(plan, dict) or "artifact_owner" not in plan:
        return None
    if (plan.get("artifact_owner") != "course-polish-coordinator"
            or plan.get("analysis_status") not in {"complete", "partial"}):
        raise WorkflowError("invalid_plan", "聚合方案缺少有效的整课汇总状态。")
    values = plan.get("section_statuses")
    if not isinstance(values, list):
        raise WorkflowError("invalid_plan", "聚合方案缺少逐节结果状态。")
    expected = {node["id"]: node for node in analysis["studio"].values()
                if node["category"] == "sequential"}
    interactions = plan.get("interactions")
    if not isinstance(interactions, list):
        raise WorkflowError("invalid_plan", "聚合方案缺少互动列表。")
    planned_ids: dict[str, list[str]] = {}
    for item in interactions:
        if isinstance(item, dict) and isinstance(item.get("section"), str):
            planned_ids.setdefault(item["section"], []).append(item.get("id"))

    statuses: dict[str, dict[str, Any]] = {}
    for value in values:
        if (not isinstance(value, dict) or not isinstance(value.get("section"), str)
                or value.get("section") not in expected
                or value.get("chapter") != expected[value["section"]]["parent"]
                or value.get("status") not in _AGGREGATE_SECTION_STATUSES):
            raise WorkflowError("invalid_plan", "聚合方案逐节状态的定位或状态无效。")
        section = value["section"]
        ids = value.get("interaction_ids", [])
        if (not isinstance(ids, list) or any(not isinstance(item_id, str) or not item_id for item_id in ids)
                or len(ids) != len(set(ids)) or section in statuses):
            raise WorkflowError("invalid_plan", "聚合方案逐节互动标识缺失、重复或覆盖不完整。")
        status = value["status"]
        planned = planned_ids.get(section, [])
        if status == "designed":
            if len(ids) != 1 or planned != ids:
                raise WorkflowError("invalid_plan", "每个已设计目标节必须恰有一个匹配互动。")
        elif status in {"duplicate_interaction_id", "invalid_plan"}:
            if planned:
                raise WorkflowError("invalid_plan", "重复或无效的互动不能进入可执行方案。")
        elif ids or planned:
            raise WorkflowError("invalid_plan", "未完成的逐节状态不能包含可执行互动。")
        if status in _PARTIAL_SECTION_STATUSES and plan["analysis_status"] != "partial":
            raise WorkflowError("invalid_plan", "存在未完成章节结果时，聚合方案必须标记为 partial。")
        if status in {"skipped", "failed", "result_unavailable", "invalid_plan", "duplicate_interaction_id"}:
            reason = value.get("reason")
            if not isinstance(reason, str) or not reason.strip():
                raise WorkflowError("invalid_plan", "跳过或失败的逐节状态必须说明原因。")
        statuses[section] = value
    if set(statuses) != set(expected) or set(planned_ids) - set(expected):
        raise WorkflowError("invalid_plan", "聚合方案逐节状态没有覆盖当前 Studio 全部小节。")
    return statuses


def _validate_plan_source_gaps(analysis: dict[str, Any], plan: Any,
                               section_statuses: dict[str, dict[str, Any]] | None) -> None:
    gaps = analysis.get("source_gaps")
    if not isinstance(gaps, list) or not gaps:
        return
    if section_statuses is None or not isinstance(plan, dict) or plan.get("analysis_status") != "partial":
        raise WorkflowError("source_mismatch", "实时教学来源存在缺口，方案没有逐节安全状态，不能开始写入。")
    normal_non_targets = {"overview", "no_structural_pair", "excluded_special_chapter", "not_target"}
    for gap in gaps:
        section = gap.get("section") if isinstance(gap, dict) else None
        status = section_statuses.get(section, {}).get("status") if isinstance(section, str) else None
        if status in normal_non_targets:
            continue
        if status not in _PARTIAL_SECTION_STATUSES:
            raise WorkflowError("source_mismatch", "实时教学来源缺口未由对应小节的安全跳过或失败状态说明。")
        if section_statuses[section].get("interaction_ids"):
            raise WorkflowError("source_mismatch", "实时教学来源缺口对应的小节仍含可执行互动。")


def _has_confirmed_gallery_captions(analysis: dict[str, Any], section: str) -> bool:
    enabling = [node for node in analysis["studio"].values()
                if node["category"] == "vertical" and node["parent"] == section
                and node["name"].strip() == "赋能内容"]
    if len(enabling) != 1:
        return False
    runtime_verticals: dict[str, dict[str, Any]] = {}
    runtime = analysis.get("runtime")
    chapters = runtime.get("chapters") if isinstance(runtime, dict) else None
    if not isinstance(chapters, list):
        return False
    for chapter in chapters:
        sections = chapter.get("sections") if isinstance(chapter, dict) else None
        if not isinstance(sections, list):
            continue
        for runtime_section in sections:
            verticals = runtime_section.get("verticals") if isinstance(runtime_section, dict) else None
            if not isinstance(verticals, list):
                continue
            for vertical in verticals:
                locator = vertical.get("block_location") if isinstance(vertical, dict) else None
                if isinstance(locator, str):
                    runtime_verticals[locator] = vertical
    source = runtime_verticals.get(enabling[0]["id"])
    blocks = source.get("blocks") if isinstance(source, dict) else None
    if not isinstance(blocks, list):
        return False
    captions = [block.get("text") for block in blocks
                if isinstance(block, dict) and block.get("category") == "imagesgallery"]
    return bool(captions) and all(isinstance(text, str) and text.strip() for text in captions)


def _plan(analysis: dict[str, Any], plan: Any) -> list[dict[str, Any]]:
    if not isinstance(plan, dict) or plan.get("source_fingerprint") != analysis["source_fingerprint"]:
        raise WorkflowError("invalid_plan", "教学方案与本次课程快照不一致，需要重新分析。")
    if ("caption_fingerprint" in plan
            and (not isinstance(plan["caption_fingerprint"], str)
                 or plan["caption_fingerprint"] != _gallery_caption_fingerprint(analysis.get("runtime")))):
        raise WorkflowError("invalid_plan", "互动方案依据的 imagesgallery 字幕或页序已变化，需要重新分析。")
    course_analysis = plan.get("course_analysis")
    if not isinstance(course_analysis, dict) or not isinstance(course_analysis.get("facts"), list) or not course_analysis["facts"] or not isinstance(course_analysis.get("inferences"), list) or not isinstance(course_analysis.get("sections"), list):
        raise WorkflowError("invalid_plan", "方案缺少整课事实、推断或逐节分析。")
    sections = course_analysis["sections"]
    expected_sections = {n["id"] for n in analysis["studio"].values() if n["category"] == "sequential"}
    if any(not isinstance(section, dict) or not isinstance(section.get("section"), str)
           or not isinstance(section.get("goal"), str) or not section["goal"].strip()
           or not isinstance(section.get("basis"), str) or not section["basis"].strip()
           or section.get("importance") not in {"重点", "普通", "概述", "其他"} for section in sections):
        raise WorkflowError("invalid_plan", "逐节分析必须说明目标、重要程度及课程依据。")
    section_ids = [section["section"] for section in sections]
    if len(section_ids) != len(set(section_ids)) or set(section_ids) != expected_sections:
        raise WorkflowError("invalid_plan", "逐节分析未覆盖 Studio 当前的全部节。")
    aggregate_statuses = _aggregate_section_statuses(analysis, plan)
    interactions = plan.get("interactions")
    if not isinstance(interactions, list):
        raise WorkflowError("invalid_plan", "教学方案缺少互动列表。")
    training_by_id = {unit["id"]: unit for unit in analysis["training"]}
    ids = set()
    grouped = {}
    for interaction in interactions:
        kind = interaction.get("type") if isinstance(interaction, dict) else None
        definition = INTERACTION_DEFINITIONS.get(kind) if isinstance(kind, str) else None
        if not isinstance(interaction, dict) or definition is None:
            raise WorkflowError("invalid_plan", "互动类型不受支持。")
        item_id = interaction.get("id")
        if (not isinstance(item_id, str) or not item_id or item_id in ids
                or item_id.startswith(POST_QUIZ_OPERATION_PREFIX)):
            raise WorkflowError("invalid_plan", "互动标识缺失或重复。")
        ids.add(item_id)
        common = all(isinstance(interaction.get(k), str) and interaction[k].strip() for k in ("title", "section", "vertical", "basis"))
        if not common or not definition["validate"](interaction):
            raise WorkflowError("invalid_plan", "互动文案、题项、选项或范围不完整。")
        unit = training_by_id.get(interaction["vertical"])
        if (not unit or unit["parent"] != interaction["section"]
                or unit["name"].strip() != "在线训战"):
            raise WorkflowError("invalid_plan", "互动必须位于其所属小节的在线训战单元。")
        grouped.setdefault(interaction["vertical"], []).append(interaction)
    if aggregate_statuses is not None:
        per_section = {}
        for item in interactions:
            per_section[item["section"]] = per_section.get(item["section"], 0) + 1
        if any(count > 1 for count in per_section.values()):
            raise WorkflowError("invalid_plan", "聚合方案每个目标节只能安排一个题后互动。")
        if any(not _has_confirmed_gallery_captions(analysis, section) for section in per_section):
            raise WorkflowError("invalid_plan", "聚合互动缺少对应赋能单元的可用 imagesgallery 字幕。")
    elif any(len(items) > 2 for items in grouped.values()):
        raise WorkflowError("invalid_plan", "每个在线训战单元最多安排两个题后互动。")
    return interactions


def _poll_fields(item: dict[str, Any]) -> dict[str, Any]:
    return {"display_name": item["title"], "question": item["question"],
            "answers": [{"key": str(i), "label": a, "img": "", "img_alt": ""} for i, a in enumerate(item["answers"])],
            "feedback": item.get("feedback", ""), "max_submissions": "1", "private_results": False,
            "enable_other_reason": False, "min_selections": item["min_selections"], "max_selections": item["max_selections"]}


def _poll_matches(block: Any, expected: dict[str, Any]) -> bool:
    if not isinstance(block, dict):
        return False
    metadata = block.get("metadata")
    if not isinstance(metadata, dict):
        return False
    for key in ("display_name", "question", "min_selections", "max_selections"):
        if metadata.get(key) != expected[key]:
            return False
    if expected.get("feedback") and metadata.get("feedback") != expected["feedback"]:
        return False
    answers = metadata.get("answers")
    return (isinstance(answers, list) and len(answers) == len(expected["answers"])
            and all(isinstance(a, dict) for a in answers)
            and [a.get("label") for a in answers] == [a["label"] for a in expected["answers"]])


def _survey_fields(item: dict[str, Any]) -> dict[str, Any]:
    title, prompt = item["title"], item["prompt"]
    display_name = title if title == prompt else f"{title}：{prompt}"
    return {"display_name": display_name,
            "questions": [{"key": str(i), "label": q, "img": "", "img_alt": ""} for i, q in enumerate(item["questions"])],
            "answers": [{"key": str(i), "label": a} for i, a in enumerate(item["answers"])],
            "feedback": item.get("feedback", ""), "max_submissions": "1", "private_results": False}


def _survey_matches(block: Any, expected: dict[str, Any]) -> bool:
    metadata = block.get("metadata") if isinstance(block, dict) else None
    if not isinstance(metadata, dict) or metadata.get("display_name") != expected["display_name"]:
        return False
    for key in ("questions", "answers"):
        actual = metadata.get(key)
        if not isinstance(actual, list) or any(not isinstance(a, dict) for a in actual):
            return False
        if [a.get("label") for a in actual] != [a["label"] for a in expected[key]]:
            return False
    return not expected.get("feedback") or metadata.get("feedback") == expected["feedback"]


def _discussion_fields(item: dict[str, Any]) -> dict[str, Any]:
    title, question = item["title"], item["question"]
    values = {"display_name": title if title == question else f"{title}：{question}"}
    for key in ("discussion_category", "discussion_target"):
        if item.get(key):
            values[key] = item[key]
    return {"values": values, "defaults": []}


def _discussion_matches(block: Any, expected: dict[str, Any]) -> bool:
    metadata = block.get("metadata") if isinstance(block, dict) else None
    return isinstance(metadata, dict) and all(metadata.get(k) == v for k, v in expected["values"].items())


def _word_cloud_fields(item: dict[str, Any]) -> dict[str, Any]:
    return {"display_name": item["title"], "instructions": item["instructions"],
            "num_inputs": item["num_inputs"], "num_top_words": 250, "display_student_percents": True}


def _word_cloud_matches(block: Any, expected: dict[str, Any]) -> bool:
    metadata = block.get("metadata") if isinstance(block, dict) else None
    return isinstance(metadata, dict) and all(metadata.get(k) == v for k, v in expected.items())


class _VisibleText(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


def _visible_text(value: str) -> str:
    parser = _VisibleText()
    parser.feed(value)
    return " ".join(" ".join(parser.parts).split())


def _debate_fields(item: dict[str, Any]) -> dict[str, Any]:
    return {"display_name": item["title"],
            "debate_title": f"<p>{escape(item['scenario'])}</p><p>{escape(item['boundary'])}</p>",
            "positive_title": item["positive_title"], "positive_description": item["positive_description"],
            "negative_title": item["negative_title"], "negative_description": item["negative_description"],
            "start_time": "2026-03-01T00:00:00.000Z", "end_time": "2050-01-01T00:00:00.000Z"}


def _debate_matches(block: Any, expected: dict[str, Any]) -> bool:
    metadata = block.get("metadata") if isinstance(block, dict) else None
    if not isinstance(metadata, dict) or not isinstance(metadata.get("debate_title"), str):
        return False
    if _visible_text(metadata["debate_title"]) != _visible_text(expected["debate_title"]):
        return False
    return all(metadata.get(k) == expected[k] for k in ("display_name", "positive_title", "positive_description",
                                                       "negative_title", "negative_description"))


def _valid_answers(item: dict[str, Any], counts: set[int] | None = None) -> bool:
    answers = item.get("answers")
    return (isinstance(answers, list) and len(answers) >= 2
            and all(isinstance(answer, str) and answer.strip() for answer in answers)
            and (counts is None or len(answers) in counts))


def _valid_voting(item: dict[str, Any]) -> bool:
    low, high = item.get("min_selections"), item.get("max_selections")
    answers = item.get("answers")
    return (isinstance(item.get("question"), str) and bool(item["question"].strip())
            and _valid_answers(item) and type(low) is int and type(high) is int
            and 1 <= low <= high <= len(answers))


def _valid_survey(item: dict[str, Any]) -> bool:
    questions = item.get("questions")
    return (isinstance(item.get("prompt"), str) and bool(item["prompt"].strip())
            and _valid_answers(item, {3, 5}) and isinstance(questions, list) and bool(questions)
            and all(isinstance(question, str) and question.strip() for question in questions))


def _valid_discussion(item: dict[str, Any]) -> bool:
    return isinstance(item.get("question"), str) and bool(item["question"].strip())


def _valid_word_cloud(item: dict[str, Any]) -> bool:
    inputs = item.get("num_inputs")
    return (isinstance(item.get("instructions"), str) and bool(item["instructions"].strip())
            and type(inputs) is int and 1 <= inputs <= 3)


def _valid_debate(item: dict[str, Any]) -> bool:
    return all(isinstance(item.get(key), str) and item[key].strip()
               for key in ("scenario", "boundary", "positive_title", "positive_description",
                           "negative_title", "negative_description"))


INTERACTION_DEFINITIONS = {
    "voting": {"category": "poll", "validate": _valid_voting, "fields": _poll_fields,
               "matches": _poll_matches,
               "signature_keys": ("question", "answers", "min_selections", "max_selections")},
    "survey": {"category": "survey", "validate": _valid_survey, "fields": _survey_fields,
               "matches": _survey_matches, "signature_keys": ("prompt", "questions", "answers")},
    "discussion": {"category": "discussion", "validate": _valid_discussion, "fields": _discussion_fields,
                   "matches": _discussion_matches, "signature_keys": ("question",)},
    "word_cloud": {"category": "word_cloud", "validate": _valid_word_cloud, "fields": _word_cloud_fields,
                   "matches": _word_cloud_matches, "signature_keys": ("instructions", "num_inputs")},
    "debate": {"category": "debate", "validate": _valid_debate, "fields": _debate_fields,
               "matches": _debate_matches,
               "signature_keys": ("scenario", "boundary", "positive_title", "positive_description",
                                  "negative_title", "negative_description")},
}


def _record(path: Path, records: dict[str, Any], key: str, value: dict[str, Any]) -> None:
    records[key] = value
    _atomic_json(path, records)


def _interaction_spec(item: dict[str, Any]) -> tuple[str, dict[str, Any], Any]:
    definition = INTERACTION_DEFINITIONS[item["type"]]
    return definition["category"], definition["fields"](item), definition["matches"]


def _post_quiz_signature(items: list[dict[str, Any]], target: str | list[str] | None) -> str:
    interactions = []
    for item in items:
        _category, fields, _matches = _interaction_spec(item)
        interactions.append({"id": item["id"], "section": item["section"],
                             "vertical": item["vertical"], "type": item["type"],
                             "basis": item["basis"], "fields": fields})
    target_key = "targets" if isinstance(target, list) else "target"
    payload = {target_key: target, "interactions": interactions}
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def _validate_resume(interactions: list[dict[str, Any]], previous_plan: Any, records: dict[str, Any]) -> None:
    old = previous_plan.get("analysis") if isinstance(previous_plan, dict) else None
    previous_items = old.get("interactions") if isinstance(old, dict) else None
    if isinstance(previous_items, list):
        active = {item.get("id") for item in previous_items if isinstance(item, dict)
                  and isinstance(records.get(item.get("id")), dict)
                  and records[item["id"]].get("status") in {"creating", "created", "configured"}}
        if not active.issubset({item["id"] for item in interactions}):
            raise WorkflowError("invalid_plan", "续跑方案缺少已有操作的互动标识，不能安全创建新互动。")
    signatures = set()
    for item in interactions:
        kind = item["type"]
        keys = INTERACTION_DEFINITIONS[kind]["signature_keys"]
        signature = json.dumps({"vertical": item["vertical"], "type": kind, "content": {key: item[key] for key in keys}},
                               ensure_ascii=False, sort_keys=True)
        if signature in signatures:
            raise WorkflowError("invalid_plan", "同一单元中的互动方案重复。")
        signatures.add(signature)

    grouped: dict[str, list[dict[str, Any]]] = {}
    for item in interactions:
        grouped.setdefault(item["vertical"], []).append(item)
    for key, record in records.items():
        if (not key.startswith(POST_QUIZ_OPERATION_PREFIX) or not isinstance(record, dict)
                or record.get("status") not in {"ready", "deleting", "deleted", "complete"}):
            continue
        vertical = key[len(POST_QUIZ_OPERATION_PREFIX):]
        items = grouped.get(vertical, [])
        targets = ([target["locator"] for target in _post_quiz_target_records(record)]
                   if isinstance(record.get("targets"), list) else record.get("target"))
        if (record.get("item_ids") != [item["id"] for item in items]
                or record.get("signature") != _post_quiz_signature(items, targets)):
            raise WorkflowError("invalid_plan", "题后互动操作已开始，续跑方案不能更换该小节的互动或顺序。")


def _new_children(index: dict[str, Any], unit: dict[str, Any], before: list[str],
                  records: dict[str, Any]) -> list[str] | None:
    current = unit["children"]
    old_now = [child for child in current if child in before]
    if len(before) != len(set(before)) or set(old_now) != set(before):
        return None
    if old_now != before:
        return None
    owned = {record.get("locator") for record in records.values()
             if isinstance(record, dict) and record.get("vertical") == unit["id"]
             and record.get("status") in {"created", "configured"}}
    return [child for child in current if child not in before and child not in owned]


def _adopt_completed_creations(index: dict[str, Any], studio: Any, records: dict[str, Any],
                              previous_plan: Any, path: Path) -> set[str]:
    uncertain: set[str] = set()
    plan = previous_plan.get("analysis") if isinstance(previous_plan, dict) else None
    items = plan.get("interactions") if isinstance(plan, dict) else None
    if not isinstance(items, list):
        return uncertain
    items_by_id = {item.get("id"): item for item in items if isinstance(item, dict) and isinstance(item.get("id"), str)}
    for item_id, record in list(records.items()):
        item = items_by_id.get(item_id)
        if not isinstance(record, dict) or record.get("status") != "creating" or not isinstance(item, dict):
            continue
        unit = index.get(record.get("vertical"))
        before = record.get("before")
        if not unit or not isinstance(before, list) or item.get("vertical") != unit["id"]:
            continue
        try:
            category, expected, matches = _interaction_spec(item)
            signature = hashlib.sha256(json.dumps({"unit": unit["id"], "fields": expected}, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
            added = _new_children(index, unit, before, records)
            if (record.get("signature") == signature and added is not None
                    and len(added) == 1 and index[added[0]]["category"] == category):
                candidate = added[0]
                uncertain.add(candidate)
                if matches(studio.get_block(candidate), expected):
                    _record(path, records, item_id, {**record, "status": "created", "locator": candidate})
                    uncertain.discard(candidate)
        except (KeyError, TypeError, WorkflowError):
            continue
    return uncertain


def _contains_problem(index: dict[str, Any], locator: str) -> tuple[bool, bool]:
    found = False
    complete = True
    pending = [locator]
    visited = set()
    while pending:
        current = pending.pop()
        if current in visited:
            continue
        visited.add(current)
        node = index.get(current)
        if not node:
            complete = False
            continue
        if node["category"] == "problem":
            found = True
            continue
        if node["category"] == "library_content" and not node["children_known"]:
            complete = False
        pending.extend(node["children"])
    return found, complete


def _post_quiz_target(index: dict[str, Any], section_id: str) -> dict[str, Any]:
    section = index.get(section_id)
    if not section or section["category"] != "sequential":
        return {"status": "ambiguous", "reason": "目标小节无法定位"}
    units = [node for node in index.values() if node["category"] == "vertical"
             and node["parent"] == section_id and node["name"].strip() == "在线训战"]
    if len(units) != 1:
        return {"status": "ambiguous", "reason": "在线训战单元无法唯一定位"}
    unit = units[0]
    if not unit["children_known"]:
        return {"status": "ambiguous", "vertical": unit["id"], "reason": "在线训战单元的组件列表无法确认"}

    quiz_positions = []
    for position, child in enumerate(unit["children"]):
        contains, complete = _contains_problem(index, child)
        if not complete:
            return {"status": "ambiguous", "vertical": unit["id"], "reason": "题库组件无法确认，不能安全定位题后区域"}
        if contains:
            quiz_positions.append(position)
    if not quiz_positions:
        return {"status": "ambiguous", "vertical": unit["id"], "reason": "在线训战中没有可定位的小测验"}

    post_quiz = unit["children"][max(quiz_positions) + 1:]
    interactions = [locator for locator in post_quiz if index[locator]["category"] in POST_QUIZ_INTERACTIONS]
    return {"status": "replace" if interactions else "empty", "vertical": unit["id"],
            "targets": interactions, "post_quiz": post_quiz}


def _post_quiz_target_records(operation: dict[str, Any]) -> list[dict[str, Any]]:
    if operation.get("version") == 2 or "targets" in operation:
        targets = operation.get("targets")
        vertical = operation.get("vertical")
        if operation.get("version") != 2 or not isinstance(targets, list):
            raise WorkflowError("invalid_checkpoint", "新版题后互动检查点的目标列表无效。")
        if not isinstance(vertical, str) or not vertical:
            raise WorkflowError("invalid_checkpoint", "新版题后互动检查点缺少在线训战定位。")
        target_ids = []
        for target in targets:
            if not isinstance(target, dict):
                raise WorkflowError("invalid_checkpoint", "新版题后互动检查点包含无效目标。")
            locator = target.get("locator")
            category = target.get("category")
            target_node = target.get("target_node")
            target_inventory = target.get("target_inventory")
            if (not isinstance(locator, str) or not locator
                    or not isinstance(category, str) or category not in POST_QUIZ_INTERACTIONS
                    or not isinstance(target_node, dict) or target_node.get("id") != locator
                    or target_node.get("category") != category or target_node.get("parent") != vertical
                    or not isinstance(target_inventory, dict) or target_inventory.get("id") != locator
                    or target_inventory.get("category") != category
                    or target_inventory.get("parent") != vertical
                    or not isinstance(target_inventory.get("saved"), dict)
                    or target_inventory["saved"].get("unconfirmed")
                    or not isinstance(target.get("status"), str)
                    or target.get("status") not in {"pending", "deleting", "deleted"}):
                raise WorkflowError("invalid_checkpoint", "新版题后互动检查点的目标记录不完整或不一致。")
            target_ids.append(locator)
        if len(target_ids) != len(set(target_ids)):
            raise WorkflowError("invalid_checkpoint", "新版题后互动检查点包含重复目标。")
        return targets

    target = operation.get("target")
    if not isinstance(target, str):
        return []
    return [{"locator": target, "category": "discussion",
             "target_node": operation.get("target_node"),
             "target_inventory": operation.get("target_inventory"),
             "status": "deleted" if operation.get("status") in {"deleted", "complete"} else "deleting"}]


def _post_quiz_target_ids(operation: dict[str, Any]) -> list[str]:
    return [target["locator"] for target in _post_quiz_target_records(operation)]


def _post_quiz_operation_key(vertical: str) -> str:
    return POST_QUIZ_OPERATION_PREFIX + vertical


def _created_interaction_locators(items: list[dict[str, Any]], records: dict[str, Any]) -> list[str]:
    locators = []
    for item in items:
        record = records.get(item["id"])
        locator = record.get("locator") if isinstance(record, dict) else None
        if isinstance(locator, str) and record.get("status") in {"created", "configured"}:
            locators.append(locator)
    return locators


def _verify_post_quiz_operation(index: dict[str, Any], operation: dict[str, Any],
                                items: list[dict[str, Any]], records: dict[str, Any],
                                path: Path, key: str) -> dict[str, Any]:
    vertical = index.get(operation.get("vertical"))
    before = operation.get("before_children")
    targets = _post_quiz_target_records(operation)
    target_ids = [target["locator"] for target in targets]
    if (not vertical or vertical["category"] != "vertical" or not isinstance(before, list)
            or len(before) != len(set(before)) or len(target_ids) != len(set(target_ids))
            or any(target not in before for target in target_ids)):
        return {"status": "unconfirmed", "reason": "题后位置记录无法核对"}

    created = _created_interaction_locators(items, records)
    target_by_id = {target["locator"]: target for target in targets}
    current_children = vertical["children"]
    current_base = [child for child in current_children if child not in created]
    expected_current_base = [child for child in before if child in current_base]
    if (current_base != expected_current_base or any(child not in before for child in current_base)
            or any(child not in current_children for child in created)):
        return {"status": "unconfirmed", "reason": "题后既有组件顺序或新增组件无法确认"}

    missing = [child for child in before if child not in current_base]
    if any(child not in target_ids for child in missing):
        return {"status": "unconfirmed", "reason": "题后非互动组件缺失或顺序发生变化"}
    for locator, target in target_by_id.items():
        actual = index.get(locator)
        if actual:
            if (actual["parent"] != vertical["id"]
                    or actual["category"] != target.get("category")):
                return {"status": "unconfirmed", "reason": "题后互动定位或类型发生变化"}
            if target.get("status") == "deleted":
                return {"status": "unconfirmed", "reason": "已确认删除的题后互动重新出现"}
        else:
            if target.get("status") not in {"deleting", "deleted"}:
                return {"status": "unconfirmed", "reason": "题后互动在检查点记录前消失"}
            if target.get("status") == "deleting":
                target["status"] = "deleted"
                _record(path, records, key, operation)

    for item, locator in zip(items, created):
        node = index.get(locator)
        expected_category = INTERACTION_DEFINITIONS[item["type"]]["category"]
        if not node or node["parent"] != vertical["id"] or node["category"] != expected_category:
            return {"status": "unconfirmed", "reason": "新互动的定位或类型无法确认"}

    target_present = any(target.get("status") != "deleted" for target in targets)
    if target_present:
        return {"status": "ready" if not missing else "deleting"}
    expected = [child for child in before if child not in target_ids] + created
    if current_children != expected:
        return {"status": "unconfirmed", "reason": "题后互动删除后的组件顺序无法确认"}
    if operation.get("status") == "complete":
        return {"status": "complete"}
    if operation.get("status") in {"deleted", "deleting", "ready"}:
        operation["status"] = "deleted"
        _record(path, records, key, operation)
    return {"status": "deleted"}


def _start_post_quiz_operation(index: dict[str, Any], analysis: dict[str, Any],
                               items: list[dict[str, Any]], target_ids: list[str],
                               path: Path, records: dict[str, Any]) -> tuple[dict[str, Any], str]:
    vertical = items[0]["vertical"]
    key = _post_quiz_operation_key(vertical)
    operation = records.get(key)
    if operation:
        was_legacy = not isinstance(operation.get("targets"), list)
        if was_legacy:
            operation = _upgrade_legacy_post_quiz_operation(
                index, analysis, items, operation, path, records, key,
            )
        existing_target_ids = _post_quiz_target_ids(operation)
        signature = _post_quiz_signature(items, existing_target_ids)
        if (operation.get("signature") != signature
                or (not was_legacy and target_ids and existing_target_ids != target_ids)
                or operation.get("item_ids") != [item["id"] for item in items]):
            raise WorkflowError("invalid_plan", "题后互动操作已开始，不能更换目标互动或互动方案。")
        return operation, key

    signature = _post_quiz_signature(items, target_ids)
    unit = index[vertical]
    inventory_by_id = {item["id"]: item for item in analysis["inventory"]}
    targets = []
    for target in target_ids:
        target_inventory = inventory_by_id.get(target)
        target_node = index.get(target)
        if (target not in unit["children"] or not target_node or not target_inventory
                or target_node["parent"] != vertical
                or target_node["category"] not in POST_QUIZ_INTERACTIONS
                or not isinstance(target_inventory.get("saved"), dict)
                or target_inventory["saved"].get("unconfirmed")):
            raise WorkflowError("structure_incomplete", "题后互动缺少可核对的课程快照。")
        targets.append({"locator": target, "category": target_node["category"],
                        "target_node": copy.deepcopy(target_node),
                        "target_inventory": copy.deepcopy(target_inventory), "status": "pending"})
    operation = {"version": 2, "status": "ready", "signature": signature,
                 "section": items[0]["section"], "vertical": vertical,
                 "target": target_ids[0] if len(target_ids) == 1 else None,
                 "targets": targets, "before_children": list(unit["children"]),
                 "item_ids": [item["id"] for item in items]}
    _record(path, records, key, operation)
    return operation, key


def _upgrade_legacy_post_quiz_operation(index: dict[str, Any], analysis: dict[str, Any],
                                        items: list[dict[str, Any]], operation: dict[str, Any],
                                        path: Path, records: dict[str, Any], key: str) -> dict[str, Any]:
    legacy_target = operation.get("target")
    legacy_signature = _post_quiz_signature(items, legacy_target)
    if (operation.get("signature") != legacy_signature
            or operation.get("item_ids") != [item["id"] for item in items]):
        raise WorkflowError("invalid_checkpoint", "旧版题后互动检查点与当前方案不一致，已停止以避免误删。")
    vertical_id = operation.get("vertical")
    before = operation.get("before_children")
    live_unit = index.get(vertical_id)
    target_missing_from_before = isinstance(legacy_target, str) and legacy_target not in before if isinstance(before, list) else True
    if (not live_unit or not isinstance(before, list) or len(before) != len(set(before))
            or target_missing_from_before):
        raise WorkflowError("invalid_checkpoint", "旧版题后互动检查点缺少可核对的原始顺序。")
    created = _created_interaction_locators(items, records)
    current_base = [child for child in live_unit["children"] if child not in created]
    if (any(child not in before for child in current_base)
            or current_base != [child for child in before if child in current_base]
            or any(child not in live_unit["children"] for child in created)):
        raise WorkflowError("invalid_checkpoint", "旧版题后互动检查点与当前 Studio 顺序不一致。")

    original_index = copy.deepcopy(index)
    old_node = operation.get("target_node")
    if isinstance(legacy_target, str) and legacy_target not in original_index:
        if not isinstance(old_node, dict) or old_node.get("id") != legacy_target:
            raise WorkflowError("invalid_checkpoint", "旧版题后删除目标缺少原始组件快照。")
        original_index[legacy_target] = copy.deepcopy(old_node)
    original_unit = original_index.get(vertical_id)
    if not original_unit or any(child not in original_index for child in before):
        raise WorkflowError("invalid_checkpoint", "旧版题后检查点无法还原完整组件列表。")
    if any(child not in before for child in current_base):
        raise WorkflowError("invalid_checkpoint", "旧版题后检查点包含未知组件。")
    missing = [child for child in before if child not in current_base]
    if any(child != legacy_target for child in missing):
        raise WorkflowError("invalid_checkpoint", "旧版运行中有多个组件状态无法确认，已停止续跑。")
    if missing and (not isinstance(operation.get("target_inventory"), dict)
                    or operation.get("status") not in {"deleting", "deleted", "complete"}):
        raise WorkflowError("invalid_checkpoint", "旧版删除状态无法确认，已停止续跑。")

    original_unit["children"] = list(before)
    state = _post_quiz_target(original_index, operation.get("section"))
    if state.get("status") not in {"replace", "empty"}:
        raise WorkflowError("invalid_checkpoint", "旧版题后区域无法从原始顺序中确认。")
    target_ids = state.get("targets", [])
    inventory_by_id = {item["id"]: item for item in analysis["inventory"]}
    target_records = []
    for locator in target_ids:
        saved_node = original_index.get(locator)
        saved_inventory = inventory_by_id.get(locator)
        if locator == legacy_target and not saved_inventory:
            saved_inventory = operation.get("target_inventory")
        saved_data = saved_inventory.get("saved") if isinstance(saved_inventory, dict) else None
        if not saved_node or not saved_inventory or (isinstance(saved_data, dict) and saved_data.get("unconfirmed")):
            raise WorkflowError("invalid_checkpoint", "旧版题后互动缺少可核对的原始组件快照。")
        status = "deleted" if locator in missing else "pending"
        target_records.append({"locator": locator, "category": saved_node["category"],
                               "target_node": copy.deepcopy(saved_node),
                               "target_inventory": copy.deepcopy(saved_inventory), "status": status})
    migrated = {**operation, "version": 2, "signature": _post_quiz_signature(items, target_ids),
                "targets": target_records,
                "status": "deleted" if target_records and all(t["status"] == "deleted" for t in target_records)
                else "deleting" if any(t["status"] == "deleted" for t in target_records)
                else "ready"}
    if not isinstance(legacy_target, str) and operation.get("status") == "complete":
        migrated["status"] = "complete"
    _record(path, records, key, migrated)
    return migrated


def _delete_post_quiz_interactions(identity: CourseIdentity, studio: Any, operation: dict[str, Any],
                                   items: list[dict[str, Any]], records: dict[str, Any],
                                   path: Path, key: str) -> dict[str, Any]:
    try:
        index = _index_tree(studio.get_course_structure(identity["course_id"]), identity["course_id"])
        state = _verify_post_quiz_operation(index, operation, items, records, path, key)
    except Exception as exc:
        result = {"status": "unconfirmed", "reason": "题后互动删除前的课程结构回读失败"}
        if isinstance(exc, WorkflowError):
            result.update({"error": exc.code, "reason": exc.message})
        return result
    if state["status"] in {"deleted", "complete"}:
        return {"status": "complete"}
    if state["status"] == "unconfirmed":
        return state

    for target in _post_quiz_target_records(operation):
        if target.get("status") == "deleted":
            continue
        locator, category = target["locator"], target["category"]
        target["status"] = "deleting"
        operation["status"] = "deleting"
        _record(path, records, key, operation)
        error = None
        try:
            delete_component = getattr(studio, "delete_component", None)
            if callable(delete_component):
                delete_component(operation["vertical"], locator, category)
            elif category == "discussion" and callable(getattr(studio, "delete_discussion", None)):
                studio.delete_discussion(operation["vertical"], locator)
            else:
                raise WorkflowError("studio_error", "Studio 客户端不支持删除该题后互动。")
        except Exception as exc:
            error = exc
        try:
            index = _index_tree(studio.get_course_structure(identity["course_id"]), identity["course_id"])
            state = _verify_post_quiz_operation(index, operation, items, records, path, key)
        except Exception as exc:
            result = {"status": "unconfirmed", "reason": "题后互动删除后的课程结构回读失败"}
            if isinstance(exc, WorkflowError):
                result.update({"error": exc.code, "reason": exc.message})
            return result
        if target.get("status") == "deleted":
            continue
        if state["status"] == "unconfirmed":
            return state
        if error:
            result = {"status": "failed" if isinstance(error, WorkflowError)
                      and error.code in {"authentication", "permission"} else "unconfirmed",
                      "reason": "Studio 未确认题后互动已删除"}
            if isinstance(error, WorkflowError):
                result.update({"error": error.code, "reason": error.message})
            return result
        return {"status": "unconfirmed", "reason": "Studio 回读仍发现待删除的题后互动"}

    try:
        index = _index_tree(studio.get_course_structure(identity["course_id"]), identity["course_id"])
        state = _verify_post_quiz_operation(index, operation, items, records, path, key)
    except Exception as exc:
        result = {"status": "unconfirmed", "reason": "题后互动最终顺序回读失败"}
        if isinstance(exc, WorkflowError):
            result.update({"error": exc.code, "reason": exc.message})
        return result
    if state["status"] in {"deleted", "complete"}:
        return {"status": "complete", "deleted": _post_quiz_target_ids(operation)}
    return state


def _analysis_input(analysis: dict[str, Any]) -> dict[str, Any]:
    """Provide teaching content and course structure without quiz content."""
    return {key: analysis[key] for key in ("identity", "studio", "runtime", "training", "inventory",
                                           "source_fingerprint", "source_gaps")}


def _apply_interaction(identity: CourseIdentity, studio: Any, item: dict[str, Any],
                       path: Path, records: dict[str, Any]) -> dict[str, Any]:
    course_id = identity["course_id"]
    index = _index_tree(studio.get_course_structure(course_id), course_id)
    unit = index.get(item["vertical"])
    section = index.get(item["section"])
    matches = [n for n in index.values() if n["category"] == "vertical" and n["parent"] == item["section"] and n["name"].strip() == "在线训战"]
    if not unit or not section or section["category"] != "sequential" or unit["parent"] != section["id"] or len(matches) != 1 or matches[0]["id"] != unit["id"]:
        return {"id": item["id"], "status": "skipped", "reason": "目标在线训战单元无法唯一定位"}
    category, expected, matches_content = _interaction_spec(item)
    signature = hashlib.sha256(json.dumps({"unit": unit["id"], "fields": expected}, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
    old = records.get(item["id"])
    if old and old.get("signature") != signature:
        return {"id": item["id"], "vertical": unit["id"], "status": "unconfirmed", "reason": "互动方案与已有操作记录不一致"}
    locator = old.get("locator") if isinstance(old, dict) else None
    if old and not locator:
        if old.get("status") == "rejected" and isinstance(old.get("before"), list) and _new_children(index, unit, old["before"], records) == []:
            old = None
        elif old.get("status") == "creating" and isinstance(old.get("before"), list):
            before = old["before"]
            added = _new_children(index, unit, before, records)
            if (added is not None and len(added) == 1
                    and index[added[0]]["category"] == category and matches_content(studio.get_block(added[0]), expected)):
                locator = added[0]
                _record(path, records, item["id"], {**old, "status": "created", "locator": locator})
            else:
                return {"id": item["id"], "vertical": unit["id"], "status": "unconfirmed", "reason": "上次创建结果无法唯一确认"}
        else:
            return {"id": item["id"], "vertical": unit["id"], "status": "unconfirmed", "reason": "上次创建结果无法唯一确认"}
    if not locator:
        before = list(unit["children"])
        checkpoint = {"status": "creating", "signature": signature, "vertical": unit["id"], "before": before}
        _record(path, records, item["id"], checkpoint)
        try:
            locator = studio.create_block(unit["id"], category)
        except Exception as exc:
            if isinstance(exc, WorkflowError) and exc.code in {"authentication", "permission"}:
                checkpoint["status"] = "rejected"
                _record(path, records, item["id"], checkpoint)
                return {"id": item["id"], "vertical": unit["id"], "status": "failed", "error": exc.code, "reason": exc.message}
            current = _index_tree(studio.get_course_structure(course_id), course_id)
            added = _new_children(current, current[unit["id"]], before, records)
            if (added is not None and len(added) == 1
                    and current[added[0]]["category"] == category and matches_content(studio.get_block(added[0]), expected)):
                locator = added[0]
            else:
                return {"id": item["id"], "vertical": unit["id"], "status": "unconfirmed", "reason": "创建结果不确定，已回读且未重复创建"}
        checkpoint.update({"status": "created", "locator": locator})
        _record(path, records, item["id"], checkpoint)
    current = _index_tree(studio.get_course_structure(course_id), course_id)
    if locator not in current or current[locator]["parent"] != unit["id"] or current[locator]["category"] != category:
        return {"id": item["id"], "vertical": unit["id"], "status": "unconfirmed", "reason": "已记录组件不在预期单元中"}
    try:
        saved_matches = matches_content(studio.get_block(locator), expected)
        if old and old.get("status") == "configured" and not saved_matches:
            return {"id": item["id"], "vertical": unit["id"], "locator": locator,
                    "status": "unconfirmed", "reason": "已完成组件的内容已变化"}
        if not saved_matches:
            getattr(studio, "configure_" + category)(unit["id"], locator, expected)
    except Exception as exc:
        if not matches_content(studio.get_block(locator), expected):
            result = {"id": item["id"], "vertical": unit["id"], "locator": locator, "status": "failed", "reason": "互动配置未确认"}
            if isinstance(exc, WorkflowError):
                result.update({"error": exc.code, "reason": exc.message})
            return result
    if not matches_content(studio.get_block(locator), expected):
        return {"id": item["id"], "vertical": unit["id"], "locator": locator, "status": "failed", "reason": "互动保存内容与方案不一致"}
    _record(path, records, item["id"], {"status": "configured", "signature": signature,
                                        "vertical": unit["id"], "locator": locator})
    return {"id": item["id"], "locator": locator, "vertical": unit["id"], "status": "complete"}


def _post_quiz_component(item: dict[str, Any], result: dict[str, Any], order: int,
                         target_ids: list[str], operation: dict[str, Any]) -> dict[str, Any]:
    result.update({"section": item["section"], "type": item["type"], "order": order,
                   "operation": "replace" if target_ids else "supplement"})
    if target_ids:
        result["replaced_interactions"] = list(target_ids)
        if (len(target_ids) == 1
                and next((target.get("category") for target in _post_quiz_target_records(operation)
                          if target.get("locator") == target_ids[0]), None) == "discussion"):
            result["replaced_discussion"] = target_ids[0]
    return result


def _post_quiz_placeholders(section: str, vertical: str | None, items: list[dict[str, Any]],
                            reason: str, *, no_op: bool = False) -> list[dict[str, Any]]:
    if items:
        results = []
        for order, item in enumerate(items, start=1):
            result = {"id": item["id"], "section": section, "status": "skipped", "reason": reason,
                      "type": item["type"], "order": order}
            if vertical:
                result["vertical"] = vertical
            if no_op:
                result["no_op"] = True
            results.append(result)
        return results
    result = {"section": section, "status": "skipped", "reason": reason}
    if vertical:
        result["vertical"] = vertical
    return [result]


def _post_quiz_failure_status(exc: Exception) -> str:
    return ("failed" if isinstance(exc, WorkflowError)
            and exc.code in {"authentication", "permission", "invalid_plan"}
            else "unconfirmed")


def _section_plan_result(section: str, vertical: str | None,
                         state: dict[str, Any]) -> dict[str, Any]:
    analysis_status = state["status"]
    normal_skips = {"not_target", "overview", "no_structural_pair", "excluded_special_chapter"}
    failure_statuses = {"failed", "result_unavailable", "invalid_plan", "duplicate_interaction_id"}
    reason = state.get("reason") or ("该小节不属于互动目标" if analysis_status in normal_skips
                                      else "该小节没有可执行的互动结果")
    result = {"section": section,
              "status": "complete" if analysis_status in normal_skips else
              "failed" if analysis_status in failure_statuses else "skipped",
              "analysis_status": analysis_status, "reason": reason,
              "interaction_ids": list(state.get("interaction_ids", []))}
    if vertical:
        result["vertical"] = vertical
    if analysis_status in normal_skips:
        result["no_op"] = True
    return result


def _process_post_quiz_unit(identity: CourseIdentity, studio: Any, analysis: dict[str, Any],
                            section: str, vertical: str, items: list[dict[str, Any]],
                            path: Path, records: dict[str, Any]) -> tuple[list[dict[str, Any]], bool]:
    course_id = identity["course_id"]
    if not items:
        return _post_quiz_placeholders(section, vertical, [],
                                       "聚合方案未提供该小节的题后互动"), False
    unreadable = [item for item in analysis["inventory"] if item["parent"] == vertical
                  and isinstance(item.get("saved"), dict) and item["saved"].get("unconfirmed")]
    if unreadable:
        results = _post_quiz_placeholders(section, vertical, items,
                                          "在线训战中的既有互动无法读取，已跳过该小节")
        results[0]["status"] = "unconfirmed"
        error = unreadable[0]["saved"].get("error")
        if error:
            results[0]["error"] = error
        return results, False
    current = _index_tree(studio.get_course_structure(course_id), course_id)
    key = _post_quiz_operation_key(vertical)
    old_operation = records.get(key)
    if old_operation:
        if not isinstance(old_operation, dict) or old_operation.get("section") != section:
            return _post_quiz_placeholders(section, vertical, items, "续跑记录指向其他小节"), False
        try:
            operation, key = _start_post_quiz_operation(
                current, analysis, items, _post_quiz_target_ids(old_operation), path, records,
            )
        except WorkflowError as exc:
            return _post_quiz_placeholders(section, vertical, items, exc.message), False
    else:
        state = _post_quiz_target(current, section)
        if state["status"] == "ambiguous":
            return _post_quiz_placeholders(section, state.get("vertical", vertical), items,
                                           state["reason"]), False
        try:
            operation, key = _start_post_quiz_operation(
                current, analysis, items, state.get("targets", []), path, records,
            )
        except WorkflowError as exc:
            return _post_quiz_placeholders(section, vertical, items, exc.message), False

    target_ids = _post_quiz_target_ids(operation)
    order_state = _verify_post_quiz_operation(current, operation, items, records, path, key)
    if order_state["status"] == "unconfirmed":
        results = _post_quiz_placeholders(section, vertical, items, order_state["reason"])
        results[0]["status"] = "unconfirmed"
        return results, False
    deletion = _delete_post_quiz_interactions(identity, studio, operation, items, records, path, key)
    if deletion["status"] != "complete":
        results = []
        for order, item in enumerate(items, start=1):
            result = {"id": item["id"], "vertical": vertical, "section": section,
                      "type": item["type"], "order": order,
                      "status": deletion["status"], "reason": deletion.get("reason", "题后互动删除未确认")}
            if target_ids:
                result["replaced_interactions"] = list(target_ids)
            if deletion.get("error"):
                result["error"] = deletion["error"]
            results.append(result)
            if order == 1:
                break
        if len(items) > len(results):
            results.extend(_post_quiz_placeholders(
                section, vertical, items[len(results):], "题后互动删除未完成，未创建新互动",
            ))
        return results, False

    results = []
    for order, item in enumerate(items, start=1):
        try:
            current = _index_tree(studio.get_course_structure(course_id), course_id)
            state = _verify_post_quiz_operation(current, operation, items, records, path, key)
        except Exception as exc:
            state = {"status": "unconfirmed", "reason": "题后位置回读失败"}
            if isinstance(exc, WorkflowError):
                state.update({"error": exc.code, "reason": exc.message})
        if state["status"] not in {"ready", "deleted", "complete"}:
            result = {"id": item["id"], "vertical": vertical, "section": section,
                      "type": item["type"], "order": order, "status": state["status"],
                      "reason": state.get("reason", "题后替换位置无法确认")}
            results.append(result)
            remaining = items[order:]
            if remaining:
                results.extend(_post_quiz_placeholders(section, vertical, remaining,
                                                       "此前互动未完成，未创建后续互动"))
            return results, False
        result = _apply_interaction(identity, studio, item, path, records)
        result = _post_quiz_component(item, result, order, target_ids, operation)
        results.append(result)
        if result["status"] != "complete":
            remaining = items[order:]
            if remaining:
                results.extend(_post_quiz_placeholders(section, vertical, remaining,
                                                       "此前互动未完成，未创建后续互动"))
            return results, False

    operation["status"] = "deleted"
    _record(path, records, key, operation)
    current = _index_tree(studio.get_course_structure(course_id), course_id)
    state = _verify_post_quiz_operation(current, operation, items, records, path, key)
    if state["status"] not in {"deleted", "complete"}:
        operation["status"] = "deleted"
        _record(path, records, key, operation)
        result = {"id": items[0]["id"], "vertical": vertical, "section": section,
                  "type": items[0]["type"], "order": 1,
                  "status": "unconfirmed", "reason": state.get("reason", "题后替换结构未能确认")}
        return [result], False
    operation["status"] = "complete"
    _record(path, records, key, operation)
    return results, True


def _process_post_quiz_sections(identity: CourseIdentity, studio: Any, analysis: dict[str, Any],
                                interactions: list[dict[str, Any]], path: Path,
                                records: dict[str, Any],
                                section_statuses: dict[str, dict[str, Any]] | None = None
                                ) -> tuple[list[dict[str, Any]], dict[str, list[str]]]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    for item in interactions:
        grouped.setdefault(item["vertical"], []).append(item)
    snapshot = analysis["studio"]
    sections = [node["id"] for node in snapshot.values() if node["category"] == "sequential"]
    components: list[dict[str, Any]] = []
    changed: dict[str, list[str]] = {}
    for section in sections:
        units = [node for node in snapshot.values() if node["category"] == "vertical"
                 and node["parent"] == section and node["name"].strip() == "在线训战"]
        section_items = [item for item in interactions if item["section"] == section]
        planned_state = section_statuses.get(section) if section_statuses is not None else None
        if planned_state is not None and planned_state["status"] != "designed":
            vertical = units[0]["id"] if len(units) == 1 else None
            components.append(_section_plan_result(section, vertical, planned_state))
            continue
        if not units:
            components.extend(_post_quiz_placeholders(section, None, section_items,
                                                       "小节中没有在线训战单元"))
            continue
        if len(units) != 1:
            components.extend(_post_quiz_placeholders(section, None, section_items,
                                                       "在线训战单元无法唯一定位"))
            continue
        vertical = units[0]["id"]
        items = grouped.get(vertical, [])
        if not items and _post_quiz_operation_key(vertical) in records:
            components.extend(_post_quiz_placeholders(section, vertical, [],
                                                       "续跑方案缺少已开始操作的互动"))
            continue
        try:
            results, modified = _process_post_quiz_unit(identity, studio, analysis, section, vertical,
                                                        items, path, records)
        except Exception as exc:
            status = _post_quiz_failure_status(exc)
            reason = exc.message if isinstance(exc, WorkflowError) else "题后互动处理或回读失败"
            results = _post_quiz_placeholders(section, vertical, items, reason)
            results[0]["status"] = status
            if isinstance(exc, WorkflowError):
                results[0]["error"] = exc.code
            for result in results[1:]:
                result["reason"] = "此前互动未完成，未创建后续互动"
            modified = False
        if planned_state is not None:
            for result in results:
                result["analysis_status"] = planned_state["status"]
        components.extend(results)
        if modified:
            changed.setdefault(section, []).append(vertical)

    for vertical, items in grouped.items():
        failures = [item for item in components if item.get("vertical") == vertical
                    and item.get("status") == "failed"]
        if not failures or failures[0].get("error") in {"authentication", "permission", "invalid_plan"}:
            continue
        section = items[0]["section"]
        try:
            retry_results, modified = _process_post_quiz_unit(
                identity, studio, analysis, section, vertical, items, path, records,
            )
        except Exception as exc:
            retry_results = _post_quiz_placeholders(
                section, vertical, items,
                exc.message if isinstance(exc, WorkflowError) else "题后互动重试或回读失败",
            )
            retry_results[0]["status"] = _post_quiz_failure_status(exc)
            modified = False
        for result in retry_results:
            result["attempts"] = 2
            if section_statuses is not None and section in section_statuses:
                result["analysis_status"] = section_statuses[section]["status"]
        positions = [index for index, item in enumerate(components) if item.get("vertical") == vertical]
        if positions:
            first = positions[0]
            components = [item for item in components if item.get("vertical") != vertical]
            components[first:first] = retry_results
        if modified:
            changed.setdefault(section, [])
            if vertical not in changed[section]:
                changed[section].append(vertical)
    return components, changed


def _training_unit_report(identity: CourseIdentity, studio: Any,
                          units: list[dict[str, Any]], original_index: dict[str, Any],
                          records: dict[str, Any]) -> tuple[list[str], list[str], dict[str, str] | None]:
    """Report whether each original training unit remains in its original place."""
    try:
        current = _index_tree(studio.get_course_structure(identity["course_id"]), identity["course_id"])
    except WorkflowError as exc:
        return [], [unit["id"] for unit in units], {"error": exc.code, "reason": exc.message}
    except Exception:
        return [], [unit["id"] for unit in units], {"error": "studio_error", "reason": "原单元最终状态无法回读。"}
    preserved, unconfirmed = [], []
    for unit in units:
        locator = unit["id"]
        actual = current.get(locator)
        operation = records.get(_post_quiz_operation_key(locator))
        targets = _post_quiz_target_ids(operation) if isinstance(operation, dict) else []
        if (actual is None or any(actual.get(key) != unit.get(key) for key in ("category", "parent", "name"))
                or not actual.get("children_known")):
            unconfirmed.append(locator)
            continue
        expected = [child for child in unit.get("children", []) if child not in targets]
        if (any(target in actual["children"] for target in targets)
                or actual["children"][:len(expected)] != expected):
            unconfirmed.append(locator)
            continue
        created = {record.get("locator") for record in records.values()
                   if isinstance(record, dict) and record.get("vertical") == locator
                   and record.get("status") in {"created", "configured"}
                   and isinstance(record.get("locator"), str)}
        extra = actual["children"][len(expected):]
        if any(child not in created for child in extra):
            unconfirmed.append(locator)
            continue

        pending = list(unit.get("children", []))
        valid = True
        while pending:
            child = pending.pop()
            if child in targets:
                continue
            before = original_index.get(child)
            after = current.get(child)
            if (not before or not after
                    or any(before.get(key) != after.get(key)
                           for key in ("category", "parent", "name", "children"))):
                valid = False
                break
            pending.extend(before["children"])
        if valid:
            preserved.append(locator)
        else:
            unconfirmed.append(locator)
    return preserved, unconfirmed, None


def _published_target_status(live: dict[str, dict[str, Any]], published: dict[str, dict[str, Any]],
                             locator: str) -> str:
    saved = live.get(locator)
    if not saved:
        return "unconfirmed"
    expected_parent_id = saved["parent"]
    live_parent = live.get(expected_parent_id)
    if (not live_parent or not live_parent["children_known"]
            or locator not in live_parent["children"]):
        return "unconfirmed"

    def expected_parent_omits_target() -> bool:
        public_parent = published.get(expected_parent_id)
        return bool(
            public_parent
            and public_parent["category"] == live_parent["category"]
            and public_parent["parent"] == live_parent["parent"]
            and public_parent["children_known"]
            and locator not in public_parent["children"]
        )

    public = published.get(locator)
    if not public or public["parent"] != expected_parent_id:
        return "failed" if expected_parent_omits_target() else "unconfirmed"
    if public["category"] != saved["category"]:
        return "unconfirmed"
    if saved["category"] == "sequential" and not public["children_known"]:
        return "unconfirmed"
    flags_failed = public.get("published") is False or public.get("has_changes") is True
    flags_complete = public.get("published") is True and public.get("has_changes") is False
    if flags_failed:
        return "failed"
    if not flags_complete or not saved["children_known"]:
        return "unconfirmed"
    if saved["category"] == "vertical":
        if public["children_known"] and public["children"] != saved["children"]:
            return "failed"
        return "complete"
    if saved["category"] == "sequential":
        return "complete" if public["children"] == saved["children"] else "failed"
    return "complete"


def _has_verified_sequential_publisher(live: dict[str, dict[str, Any]],
                                       publishers: dict[str, Any]) -> bool:
    for locator in publishers:
        section = live.get(locator)
        if (not section or section["category"] != "sequential"
                or not section["children_known"]):
            continue
        verticals = [live.get(target) for target in publishers
                     if live.get(target, {}).get("category") == "vertical"
                     and live[target]["parent"] == locator]
        if (verticals and all(vertical and vertical["children_known"]
                              and vertical["id"] in section["children"]
                              for vertical in verticals)):
            return True
    return False


def _publish_and_verify(identity: CourseIdentity, studio: Any, live: dict[str, dict[str, Any]],
                        publishers: dict[str, Any]) -> dict[str, Any]:
    attempts = {locator: 0 for locator in publishers}
    errors: dict[str, Any] = {}

    def read_publication() -> dict[str, dict[str, Any]]:
        return _index_tree(studio.get_course_publication_structure(identity["course_id"]),
                           identity["course_id"], publication=True)

    def read_states(published: dict[str, dict[str, Any]]) -> dict[str, str]:
        return {locator: _published_target_status(live, published, locator)
                for locator in publishers}

    initial_read_failed = False
    try:
        published = read_publication()
    except Exception as exc:
        if not _has_verified_sequential_publisher(live, publishers):
            result = {"status": "unconfirmed", "attempts": attempts, "reason": "发布状态回读失败"}
            if isinstance(exc, WorkflowError):
                result.update({"error": exc.code, "reason": exc.message})
            return result
        initial_read_failed = True
        published = {}

    states = ({locator: "unconfirmed" for locator in publishers} if initial_read_failed
              else read_states(published))
    if all(state == "complete" for state in states.values()):
        return {"status": "complete", "attempts": attempts}

    incomplete_published_sections = {
        locator for locator in publishers
        if (live.get(locator, {}).get("category") == "sequential"
            and live[locator]["children_known"]
            and (not published.get(locator)
                 or (published[locator]["category"] == "sequential"
                     and published[locator]["parent"] == live[locator]["parent"]
                     and not published[locator]["children_known"])))
    }
    if initial_read_failed:
        pending = list(publishers)
    else:
        incomplete_published_targets = set(incomplete_published_sections)
        incomplete_published_targets.update(
            locator for locator in publishers
            if (live.get(locator, {}).get("category") == "vertical"
                and live[locator]["parent"] in incomplete_published_sections)
        )
        pending = [locator for locator, state in states.items()
                   if state == "failed" or locator in incomplete_published_targets]
    if (not pending and any(not live.get(locator) or not live[locator]["children_known"]
                            for locator in publishers)):
        return {"status": "unconfirmed", "attempts": attempts,
                "reason": "Studio 当前大纲未返回可核对的组件子级"}
    if not pending:
        return {"status": "unconfirmed", "attempts": attempts,
                "reason": "Studio 发布状态或组件顺序无法确认"}

    while pending:
        for locator in pending:
            attempts[locator] += 1
            try:
                publishers[locator]()
                errors.pop(locator, None)
            except Exception as exc:
                errors[locator] = exc
        try:
            published = read_publication()
        except Exception as exc:
            result = {"status": "unconfirmed", "attempts": attempts, "reason": "发布后 Studio 状态回读失败"}
            if isinstance(exc, WorkflowError):
                result.update({"error": exc.code, "reason": exc.message})
            return result

        states = read_states(published)
        if all(state == "complete" for state in states.values()):
            return {"status": "complete", "attempts": attempts}

        pending = []
        for locator, state in states.items():
            error = errors.get(locator)
            retryable = not isinstance(error, WorkflowError) or error.code not in {"authentication", "permission"}
            if state == "failed" and attempts[locator] == 1 and retryable:
                pending.append(locator)
        if not pending:
            uncertain = any(state == "unconfirmed" for state in states.values())
            result = {"status": "unconfirmed" if uncertain else "failed", "attempts": attempts,
                      "reason": "Studio 发布状态或组件顺序无法确认" if uncertain
                      else "Studio 回读显示组件缺失、顺序错误或未发布"}
            final_errors = {locator: error for locator, error in errors.items()
                            if states.get(locator) != "complete"}
            if len(final_errors) == 1:
                _locator, error = next(iter(final_errors.items()))
                if isinstance(error, WorkflowError):
                    result.update({"error": error.code, "reason": error.message})
            elif final_errors:
                result["errors"] = {locator: {"error": error.code, "reason": error.message}
                                    if isinstance(error, WorkflowError) else {"reason": "发布请求失败"}
                                    for locator, error in final_errors.items()}
            return result

    return {"status": "unconfirmed", "attempts": attempts, "reason": "Studio 发布状态无法确认"}


def _verify_post_publish_interactions(studio: Any, live: dict[str, dict[str, Any]],
                                        vertical: str, items: list[dict[str, Any]],
                                        records: dict[str, Any], path: Path) -> dict[str, Any]:
    operation_key = _post_quiz_operation_key(vertical)
    operation = records.get(operation_key)
    if not isinstance(operation, dict):
        return {"status": "unconfirmed", "reason": "Studio 题后顺序缺少操作记录"}
    order = _verify_post_quiz_operation(live, operation, items, records, path, operation_key)
    if order["status"] != "complete":
        return {"status": "unconfirmed", "reason": order.get("reason", "Studio 题后顺序无法确认")}

    for item in items:
        record = records.get(item["id"])
        locator = record.get("locator") if isinstance(record, dict) else None
        if not isinstance(locator, str) or record.get("status") not in {"created", "configured"}:
            continue
        category, expected, matches_content = _interaction_spec(item)
        node = live.get(locator)
        if not node or node["parent"] != vertical or node["category"] != category:
            return {"status": "failed", "reason": "Studio 回读未找到方案中的互动组件"}
        try:
            saved = studio.get_block(locator)
        except WorkflowError as exc:
            return {"status": "unconfirmed", "error": exc.code, "reason": exc.message}
        except Exception:
            return {"status": "unconfirmed", "reason": "Studio 互动数据回读失败"}
        if not matches_content(saved, expected):
            return {"status": "failed", "reason": "Studio 回读的互动内容与方案不一致"}
    return {"status": "complete"}


def _publish_post_quiz_sections(identity: CourseIdentity, studio: Any,
                                changed_sections: dict[str, list[str]],
                                interactions: list[dict[str, Any]], records: dict[str, Any],
                                path: Path) -> list[dict[str, Any]]:
    publications = []
    course_id = identity["course_id"]
    items_by_vertical: dict[str, list[dict[str, Any]]] = {}
    for item in interactions:
        items_by_vertical.setdefault(item["vertical"], []).append(item)

    for section, verticals in changed_sections.items():
        try:
            live = _index_tree(studio.get_course_structure(course_id), course_id)
            section_node = live.get(section)
            if not section_node or section_node["category"] != "sequential":
                publications.append({"section": section, "status": "skipped",
                                     "reason": "受影响的小节无法确认", "verticals": []})
                continue
            publishers = {section: lambda locator=section: studio.publish_sequential(locator)}
            for vertical in verticals:
                node = live.get(vertical)
                if (not node or node["category"] != "vertical" or node["parent"] != section
                        or node["name"].strip() != "在线训战"):
                    raise WorkflowError("structure_incomplete", "受影响的在线训战单元无法确认。")
                publishers[vertical] = lambda locator=vertical: studio.publish_vertical(locator)
            verified = _publish_and_verify(identity, studio, live, publishers)
            entry = {"section": section, "status": verified["status"],
                     "vertical": verticals[0] if len(verticals) == 1 else None,
                     "attempts": max(verified["attempts"].values(), default=0),
                     "publish_attempts": verified["attempts"], "verticals": []}
            for key in ("error", "reason", "errors"):
                if key in verified:
                    entry[key] = verified[key]
            try:
                final_live = _index_tree(studio.get_course_structure(course_id), course_id)
                published = _index_tree(studio.get_course_publication_structure(course_id),
                                        course_id, publication=True)
                section_status = _published_target_status(final_live, published, section)
                if section_status == "failed" or (section_status == "unconfirmed"
                                                   and entry["status"] == "complete"):
                    entry["status"] = section_status
                for vertical in verticals:
                    items = items_by_vertical.get(vertical, [])
                    saved_status = _published_target_status(final_live, published, vertical)
                    content_status = _verify_post_publish_interactions(
                        studio, final_live, vertical, items, records, path,
                    )
                    if saved_status == "failed" or content_status["status"] == "failed":
                        vertical_status = "failed"
                    elif saved_status != "complete" or content_status["status"] != "complete":
                        vertical_status = "unconfirmed"
                    else:
                        vertical_status = "complete"
                    vertical_result = {"vertical": vertical, "status": vertical_status}
                    for key in ("error", "reason"):
                        if key in content_status:
                            vertical_result[key] = content_status[key]
                    entry["verticals"].append(vertical_result)
                    if vertical_status == "failed" or (vertical_status == "unconfirmed"
                                                        and entry["status"] == "complete"):
                        entry["status"] = vertical_status
            except Exception as exc:
                entry["status"] = "unconfirmed"
                entry["reason"] = "发布后 Studio 结构或互动数据回读失败"
                if isinstance(exc, WorkflowError):
                    entry.update({"error": exc.code, "reason": exc.message})
                entry["verticals"] = [{"vertical": vertical, "status": "unconfirmed"}
                                       for vertical in verticals]
            publications.append(entry)
        except Exception as exc:
            entry = {"section": section, "status": "unconfirmed",
                     "reason": "发布后 Studio 状态回读失败",
                     "verticals": [{"vertical": vertical, "status": "unconfirmed"}
                                   for vertical in verticals]}
            if isinstance(exc, WorkflowError):
                entry.update({"error": exc.code, "reason": exc.message})
            publications.append(entry)
    return publications


def run_course(course_url: str, *, mcp: Any, studio: Any, analyze: Any, work_root: Path) -> dict[str, Any]:
    """Run the public course workflow with host MCP, Studio and planning adapters."""
    try:
        identity = course_identity(course_url)
        directory = _course_dir(Path(work_root), identity)
        directory.mkdir(parents=True, exist_ok=True)
        actions_path = directory / "actions.json"
        actions = _load_json(actions_path, {})
        previous_plan = _load_json(directory / "plan.json", {})
        if not isinstance(actions, dict) or actions and not isinstance(previous_plan.get("analysis") if isinstance(previous_plan, dict) else None, dict):
            raise WorkflowError("invalid_checkpoint", "已有操作记录缺少对应的已保存方案，无法安全续跑。")

        analysis = _collect(identity, mcp, studio, actions, previous_plan, actions_path,
                            allow_source_gaps=True)
        _atomic_json(directory / "analysis-input.json", _analysis_input(analysis))
        proposed = analyze(analysis) if analyze else None
        if proposed is None:
            return {"status": "analysis_required", "work_dir": str(directory), "message": "课程资料已核对，等待教学分析方案。"}
        interactions = _plan(analysis, proposed)
        section_statuses = _aggregate_section_statuses(analysis, proposed)
        _validate_plan_source_gaps(analysis, proposed, section_statuses)
        _validate_resume(interactions, previous_plan, actions)
        _atomic_json(directory / "plan.json", {"analysis": proposed})

        components, changed_sections = _process_post_quiz_sections(
            identity, studio, analysis, interactions, actions_path, actions, section_statuses,
        )
        publications = _publish_post_quiz_sections(identity, studio, changed_sections,
                                                interactions, actions, actions_path)

        preserved, unconfirmed, unit_read_error = _training_unit_report(
            identity, studio, analysis["training"], analysis["studio"], actions,
        )
        training_units = {"preserved": preserved, "unconfirmed": unconfirmed}
        if unit_read_error:
            training_units["read_error"] = unit_read_error
        components_complete = all(item["status"] == "complete" or item.get("no_op") for item in components)
        status = "complete" if (not unconfirmed and not unit_read_error and components_complete
                                and all(item["status"] == "complete" for item in publications)) else "partial"
        result = {"status": status, "course_id": identity["course_id"],
                  "analysis_status": proposed.get("analysis_status") if isinstance(proposed, dict) else None,
                  "components": components,
                  "publications": publications, "training_units": training_units,
                  "work_dir": str(directory)}
        _atomic_json(directory / "result.json", result)
        return result
    except WorkflowError as exc:
        return {"status": "failed", "error": exc.code, "message": exc.message}
