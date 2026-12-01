from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import tempfile
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from html import escape
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, TypedDict
from urllib.parse import unquote, urlsplit, urlunsplit


COURSE_RE = re.compile(r"^course-v1:([A-Za-z0-9._-]+)\+([A-Za-z0-9._-]+)\+([A-Za-z0-9._-]+)$")
BLOCK_RE = re.compile(r"^block-v1:([A-Za-z0-9._-]+)\+([A-Za-z0-9._-]+)\+([A-Za-z0-9._-]+)\+type@([A-Za-z0-9_-]+)\+block@([A-Za-z0-9._-]+)$")
INTERACTIONS = {"poll", "survey", "discussion", "word_cloud", "debate"}
INVENTORY_TYPES = INTERACTIONS | {"edx_sga", "problem", "course_satisfaction"}
KNOWN_NONQUESTION_TYPES = INTERACTIONS | {"html", "video", "audio", "imagesgallery", "edx_sga", "course_satisfaction"}
QUESTION_MESSAGE = "无法获取原课程的习题组件内容"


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
        has_actions = any((legacy / name).exists() for name in ("actions.json", "exam-actions.json"))
        if old_identity == identity:
            if any((current / name).exists() for name in ("actions.json", "exam-actions.json", "plan.json")):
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


def _has_unknown_container_children(node: dict[str, Any]) -> bool:
    if node.get("category") not in {"chapter", "sequential", "vertical"}:
        return False
    if "children_known" in node:
        return node["children_known"] is not True
    # Legacy migration snapshots did not record whether an empty container's child list was known.
    return not bool(node.get("children"))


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
                studio_index: dict[str, dict[str, Any]]) -> None:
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
    for chapter in chapters:
        chapter_id = match(chapter, "chapter", root)
        if not isinstance(chapter.get("sections"), list):
            raise WorkflowError("source_mismatch", "实时课程节结构不完整。")
        for section in chapter["sections"]:
            section_id = match(section, "sequential", chapter_id)
            if not isinstance(section.get("verticals"), list):
                raise WorkflowError("source_mismatch", "实时课程单元结构不完整。")
            for vertical in section["verticals"]:
                vertical_id = match(vertical, "vertical", section_id)
                if vertical_id in runtime_verticals:
                    raise WorkflowError("source_mismatch", "实时课程单元定位重复。")
                runtime_verticals.add(vertical_id)
                if not isinstance(vertical.get("blocks"), list):
                    raise WorkflowError("source_mismatch", "实时课程讲解内容不完整。")
                texts = {" ".join(block["text"].split()) for block in vertical["blocks"]
                         if isinstance(block, dict) and isinstance(block.get("text"), str) and block["text"].strip()}
                runtime_distinct_text_counts[vertical_id] = len(texts)
    teaching = {node["id"] for node in studio_index.values()
                if node["category"] == "vertical" and node["name"].strip() == "赋能内容"}
    if not teaching.issubset(runtime_verticals):
        raise WorkflowError("source_mismatch", "实时课程内容缺少 Studio 中的赋能内容单元。")
    for locator in teaching:
        parent = studio_index[locator]["parent"]
        if sum(studio_index[other]["parent"] == parent for other in teaching) != 1:
            continue
        children = [studio_index[child] for child in studio_index[locator]["children"]]
        text_components = [child for child in children if child["category"] in {"html", "imagesgallery"}]
        lecture_components = [child for child in text_components if child["name"].strip() != "本节要点"]
        required = len(lecture_components) + int(len(lecture_components) != len(text_components))
        if not lecture_components or runtime_distinct_text_counts[locator] < required:
            raise WorkflowError("source_mismatch", "实时讲解缺失或无法覆盖 Studio 中的教学内容。")


def _text(element: ET.Element | None) -> str:
    return " ".join(" ".join(element.itertext()).split()) if element is not None else ""


def _question_records(block: dict[str, Any], locator: str, parent: str) -> list[dict[str, Any]]:
    data = block.get("data")
    if not isinstance(data, str) or not data.strip():
        raise ValueError("empty")
    metadata = block.get("metadata") or {}
    if not isinstance(metadata, dict):
        raise ValueError("invalid metadata")
    try:
        root = ET.fromstring(data)
    except ET.ParseError as exc:
        raise ValueError("invalid XML") from exc
    responses = [x for x in root.iter() if x.tag in {"multiplechoiceresponse", "choiceresponse"}]
    other = [x for x in root.iter() if isinstance(x.tag, str) and x.tag.endswith("response") and x.tag not in {"multiplechoiceresponse", "choiceresponse"}]
    if not responses or other:
        raise ValueError("unsupported question")
    records = []
    for index, response in enumerate(responses):
        label = response.find(".//label")
        prompt = _text(label)
        choices = response.findall(".//choice")
        markers = [str(c.get("correct", "")).lower() for c in choices]
        options = [{"text": _text(c), "correct": c.get("correct", "").lower() == "true"} for c in choices]
        if (not prompt or not options or any(not o["text"] for o in options)
                or any(marker not in {"true", "false"} for marker in markers)
                or not any(o["correct"] for o in options)
                or response.tag == "multiplechoiceresponse" and markers.count("true") != 1):
            raise ValueError("incomplete question")
        solution = response.find(".//solution")
        if solution is None and len(responses) == 1:
            solution = root.find(".//solution")
        records.append({"id": f"{locator}#{index + 1}", "source_locator": locator,
                        "source_vertical": parent, "response_index": index + 1,
                        "prompt": prompt, "options": options, "solution": _text(solution),
                        "source_xml": data, "response_xml": ET.tostring(response, encoding="unicode"),
                        "markdown": metadata.get("markdown", ""),
                        "source_settings": {key: metadata.get(key)
                                            for key in ("weight", "max_attempts", "due", "display_name")}})
    return records


def _fingerprint(stable: dict[str, Any], records: dict[str, Any], uncertain: set[str]) -> str:
    index = stable["studio"]
    owned = {record.get("locator") for record in records.values()
             if isinstance(record, dict) and record.get("status") in {"created", "configured"}
             and isinstance(record.get("locator"), str)} | uncertain
    structure = {}
    for locator, node in index.items():
        if locator in owned:
            continue
        children = [child for child in node["children"] if child not in owned]
        summaries = [child for child in children if index[child]["name"].strip() == "本节要点"]
        if len(summaries) == 1:
            children = [child for child in children if child != summaries[0]] + summaries
        structure[locator] = {key: node[key] for key in ("id", "parent", "category", "name")}
        structure[locator]["children"] = children
    runtime = copy.deepcopy(stable["runtime"])
    for chapter in runtime["chapters"]:
        for section in chapter["sections"]:
            for vertical in section["verticals"]:
                vertical["blocks"] = sorted(vertical["blocks"], key=lambda block: json.dumps(block, ensure_ascii=False, sort_keys=True))
    inventory = []
    for item in stable["inventory"]:
        if item["id"] not in owned:
            saved = item["saved"]
            inventory.append({"id": item["id"], "data": saved.get("data"), "metadata": saved.get("metadata")})
    questions = [{key: value for key, value in question.items() if key not in {"source_reconciliation", "source_settings"}}
                 for question in stable["questions"]]
    data = {"identity": stable["identity"], "studio": structure, "runtime": runtime,
            "questions": questions, "incomplete": stable["incomplete"], "inventory": inventory}
    return hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def _collect(identity: CourseIdentity, mcp: Any, studio: Any, records: dict[str, Any],
             previous_plan: Any, records_path: Path) -> dict[str, Any]:
    from .exam import load_migration, reconcile_snapshot

    course_id, tenant = identity["course_id"], identity["tenant"]
    tree = studio.get_course_structure(course_id)
    index = _index_tree(tree, course_id)
    base = mcp.get_lms_base(tenant)
    runtime = _json_value(mcp.get_runtime_course_content(tenant, course_id))
    snapshot, exam_actions = load_migration(records_path.parent, identity)
    deleted, unconfirmed = set(), set()
    unknown_original = []
    if snapshot is not None:
        if not isinstance(runtime, dict):
            raise WorkflowError("source_mismatch", "实时课程内容不可读取。")
        index, runtime, deleted, unconfirmed = reconcile_snapshot(index, runtime, snapshot, exam_actions)
    elif isinstance(runtime, dict) and isinstance(runtime.get("chapters"), list):
        runtime = copy.deepcopy(runtime)
        course_parts = COURSE_RE.fullmatch(course_id).groups()
        for chapter in runtime["chapters"]:
            sections = chapter.get("sections") if isinstance(chapter, dict) else None
            for section in sections if isinstance(sections, list) else []:
                if not isinstance(section, dict) or not isinstance(section.get("verticals"), list):
                    continue
                kept = []
                for vertical in section.get("verticals", []):
                    if not isinstance(vertical, dict):
                        kept.append(vertical)
                        continue
                    locator = vertical.get("block_location")
                    block_match = BLOCK_RE.fullmatch(locator or "")
                    parent = index.get(section.get("block_location"))
                    if (locator not in index and vertical.get("name", "").strip() == "在线训战"
                            and block_match and block_match.groups()[:3] == course_parts
                            and block_match.group(4) == "vertical" and parent
                            and parent["category"] == "sequential"):
                        if locator in unknown_original:
                            raise WorkflowError("source_mismatch", "实时课程结构中的原单元定位重复。")
                        unknown_original.append(locator)
                    else:
                        kept.append(vertical)
                section["verticals"] = kept
    _verify_mcp(identity, base, runtime, index)
    training = [n for n in index.values() if n["category"] == "vertical" and n["name"].strip() == "在线训战"]
    questions, incomplete = [], list(unknown_original)
    incomplete_reasons = {locator: {"error": "original_unit_unconfirmed", "reason": "MCP 仍有原单元但 Studio 中已缺失，无法确认原题完整性。"}
                          for locator in unknown_original}
    training_descendants: set[str] = set()
    for unit in training:
        if unit["id"] in deleted | unconfirmed:
            pending = list(unit["children"])
            unit_descendants = set()
            while pending:
                child = pending.pop(0)
                unit_descendants.add(child)
                training_descendants.add(child)
                pending.extend(index[child]["children"])
            if unit["id"] in deleted:
                restored_tree = {unit["id"], *unit_descendants}
                if any(_has_unknown_container_children(index[locator]) for locator in restored_tree):
                    incomplete.append(unit["id"])
                    incomplete_reasons[unit["id"]] = {
                        "error": "original_unit_structure_incomplete",
                        "reason": "原题快照未能确认原单元的子组件列表完整性，无法确认题库是否完整。",
                    }
                else:
                    questions.extend(copy.deepcopy([q for q in snapshot["questions"] if q["source_vertical"] == unit["id"]]))
            else:
                incomplete.append(unit["id"])
                incomplete_reasons[unit["id"]] = {"error": "original_unit_unconfirmed", "reason": "原单元缺失或状态变化，无法确认原题完整性。"}
            continue
        if _has_unknown_container_children(unit):
            incomplete.append(unit["id"])
            incomplete_reasons[unit["id"]] = {
                "error": "original_unit_structure_incomplete",
                "reason": "Studio 未返回原单元的子组件列表，无法确认原题完整性。",
            }
            continue
        start = len(questions)
        pending = list(unit["children"])
        while pending:
            child = pending.pop(0)
            entry = index[child]
            training_descendants.add(child)
            if _has_unknown_container_children(entry):
                incomplete.append(child)
                incomplete_reasons[child] = {
                    "error": "original_unit_structure_incomplete",
                    "reason": "Studio 未返回原单元后代的子组件列表，无法确认题目是否完整。",
                }
                continue
            pending.extend(entry["children"])
            if entry["category"] != "problem":
                if not entry["children"] and entry["category"] not in KNOWN_NONQUESTION_TYPES:
                    incomplete.append(child)
                    incomplete_reasons[child] = {
                        "error": "unknown_component_type",
                        "reason": "未知组件类型，无法确认是否包含题目内容。",
                    }
                continue
            try:
                block = studio.get_block(child)
            except WorkflowError as exc:
                if exc.code in {"authentication", "permission", "network", "timeout", "tenant_mismatch"}:
                    raise
                incomplete.append(child)
                incomplete_reasons[child] = {"error": exc.code, "reason": exc.message}
                continue
            except (OSError, ConnectionError) as exc:
                raise WorkflowError("network", "读取原题时网络连接失败。") from exc
            except Exception:
                incomplete.append(child)
                incomplete_reasons[child] = {"error": "component_read", "reason": "原习题组件无法读取。"}
                continue
            if not isinstance(block, dict):
                incomplete.append(child)
                incomplete_reasons[child] = {
                    "error": "component_response",
                    "reason": "Studio 原题组件响应格式无法识别。",
                }
                continue
            if block.get("id", child) != child:
                incomplete.append(child)
                incomplete_reasons[child] = {
                    "error": "component_locator",
                    "reason": "Studio 返回的组件 locator 与请求不一致。",
                }
                continue
            try:
                for question in _question_records(block, child, unit["id"]):
                    question["source_reconciliation"] = "studio_current"
                    questions.append(question)
            except ValueError:
                incomplete.append(child)
                incomplete_reasons[child] = {"error": "question_incomplete", "reason": "原题题干、选项或答案无法完整读取。"}
        if deleted:
            prior = [q for q in snapshot["questions"] if q["source_vertical"] == unit["id"]]
            relevant = ("id", "source_xml", "markdown", "source_settings", "prompt", "options", "solution")
            before = [{k: q.get(k) for k in relevant} for q in prior]
            after = [{k: q.get(k) for k in relevant} for q in questions[start:]]
            if before != after:
                incomplete.append(unit["id"])
                incomplete_reasons[unit["id"]] = {"error": "original_changed", "reason": "部分原单元已删除，剩余原题与快照不一致。"}
    uncertain = _adopt_completed_creations(index, studio, records, previous_plan, records_path)
    inventory = []
    owned = {record.get("locator") for record in records.values()
             if isinstance(record, dict) and isinstance(record.get("locator"), str)} | uncertain
    for block in index.values():
        if block["category"] not in INVENTORY_TYPES:
            continue
        if block["id"] not in training_descendants:
            try:
                saved = studio.get_block(block["id"])
            except WorkflowError as exc:
                if block["id"] not in owned:
                    raise
                saved = {"unconfirmed": True, "error": exc.code}
            inventory.append({**block, "saved": saved})
    stable = {"identity": identity, "studio": index, "runtime": runtime,
              "questions": questions, "incomplete": incomplete, "incomplete_reasons": incomplete_reasons,
              "training": training, "inventory": inventory, "migration_resumed": snapshot is not None,
              "migration_deleted": sorted(deleted)}
    fingerprint = _fingerprint(stable, records, uncertain)
    return {**stable, "source_fingerprint": fingerprint}


def _plan(analysis: dict[str, Any], plan: Any, skip_exam: bool) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    if not isinstance(plan, dict) or plan.get("source_fingerprint") != analysis["source_fingerprint"]:
        raise WorkflowError("invalid_plan", "教学方案与本次课程快照不一致，需要重新分析。")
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
    interactions = plan.get("interactions")
    if not isinstance(interactions, list):
        raise WorkflowError("invalid_plan", "教学方案缺少互动列表。")
    ids = set()
    for interaction in interactions:
        kind = interaction.get("type") if isinstance(interaction, dict) else None
        definition = INTERACTION_DEFINITIONS.get(kind) if isinstance(kind, str) else None
        if not isinstance(interaction, dict) or definition is None:
            raise WorkflowError("invalid_plan", "互动类型不受支持。")
        item_id = interaction.get("id")
        if not isinstance(item_id, str) or not item_id or item_id in ids:
            raise WorkflowError("invalid_plan", "互动标识缺失或重复。")
        ids.add(item_id)
        common = all(isinstance(interaction.get(k), str) and interaction[k].strip() for k in ("title", "section", "vertical", "basis"))
        if not common or not definition["validate"](interaction):
            raise WorkflowError("invalid_plan", "互动文案、题项、选项或范围不完整。")
    if skip_exam:
        return interactions, {"selected": [], "excluded": [], "skipped": True,
                              "reason": "原题未读全" if analysis["incomplete"] else "课程没有原题",
                              "preserved_units": [unit["id"] for unit in analysis["training"]]}
    exam = plan.get("exam")
    if not isinstance(exam, dict) or not isinstance(exam.get("selected"), list) or not isinstance(exam.get("excluded"), list):
        raise WorkflowError("invalid_plan", "教学方案缺少原题选题或排除说明。")
    available = {q["id"]: q for q in analysis["questions"]}
    selected = exam["selected"]
    excluded = exam["excluded"]
    if (any(not isinstance(i, str) or i not in available for i in selected) or len(set(selected)) != len(selected)
            or any(not isinstance(x, dict) or not isinstance(x.get("id"), str) or x["id"] not in available
                   or x.get("kind") not in {"answer_conflict", "unusable", "not_selected"}
                   or not isinstance(x.get("reason"), str) or not x["reason"].strip() for x in excluded)):
        raise WorkflowError("invalid_plan", "选题必须指向原题并说明排除原因。")
    excluded_ids = [x["id"] for x in excluded]
    if len(set(excluded_ids)) != len(excluded_ids) or set(selected) & set(excluded_ids) or set(selected) | set(excluded_ids) != set(available):
        raise WorkflowError("invalid_plan", "选题和排除项必须覆盖且仅覆盖全部原题。")
    unusable = sum(x["kind"] in {"answer_conflict", "unusable"} for x in excluded)
    if len(selected) != min(10, len(available) - unusable):
        raise WorkflowError("invalid_plan", "实际选题数量与可用题数量不符。")
    return interactions, {"selected": [available[i] for i in selected], "excluded": excluded, "skipped": False}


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


class _RenderedVertical(HTMLParser):
    VOID_ELEMENTS = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta",
                     "param", "source", "track", "wbr"}

    def __init__(self, locator: str, course_id: str) -> None:
        super().__init__(convert_charrefs=True)
        self.locator = locator
        self.course_parts = COURSE_RE.fullmatch(course_id).groups()
        self.root_count = 0
        self.root_closed = 0
        self.vert_mod_count = 0
        self.vert_mod_closed = 0
        self.children: list[str] = []
        self.child_positions: set[int] = set()
        self.incomplete = False
        self.stack: list[tuple[str, bool, str | None]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        fields = dict(attrs)
        classes = set((fields.get("class") or "").split())
        parent_role = self.stack[-1][2] if self.stack else None
        is_root = (fields.get("data-usage-id") == self.locator
                   and (fields.get("data-block-type") == "vertical"
                        or "xblock-student_view-vertical" in classes))
        if is_root:
            self.root_count += 1
        role = None
        if parent_role == "root" and tag.lower() == "div" and "vert-mod" in classes:
            self.vert_mod_count += 1
            if self.vert_mod_count != 1:
                self.incomplete = True
            role = "vert_mod"
        elif (parent_role == "vert_mod" and tag.lower() == "div"
              and ("vert" in classes or any(name.startswith("vert-") for name in classes))):
            numbered = [name for name in classes if re.fullmatch(r"vert-\d+", name)]
            if "vert" not in classes or len(numbered) != 1:
                self.incomplete = True
            else:
                position = int(numbered[0].removeprefix("vert-"))
                child = fields.get("data-id")
                match = BLOCK_RE.fullmatch(child or "")
                if (not match or match.groups()[:3] != self.course_parts or child in self.children
                        or position in self.child_positions):
                    self.incomplete = True
                else:
                    self.children.append(child)
                    self.child_positions.add(position)
        if is_root:
            role = "root"
        if tag.lower() not in self.VOID_ELEMENTS:
            self.stack.append((tag.lower(), is_root, role))

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        if tag.lower() not in self.VOID_ELEMENTS:
            self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index][0] == tag:
                closing = self.stack[index:]
                self.root_closed += sum(1 for _, _, role in closing if role == "root")
                self.vert_mod_closed += sum(1 for _, _, role in closing if role == "vert_mod")
                del self.stack[index:]
                return


def _rendered_children(studio: Any, identity: CourseIdentity, locator: str) -> tuple[list[str] | None, dict[str, str] | None]:
    try:
        markup = studio.get_learner_block(locator)
    except WorkflowError as exc:
        return None, {"error": exc.code, "reason": exc.message}
    except Exception:
        return None, {"error": "studio_error", "reason": "学员端单元内容回读失败。"}
    if not isinstance(markup, str) or not markup.strip():
        return None, {"reason": "学员端单元响应为空。"}
    parser = _RenderedVertical(locator, identity["course_id"])
    try:
        parser.feed(markup)
        parser.close()
    except Exception:
        return None, {"reason": "学员端单元 HTML 无法完整解析。"}
    if (parser.incomplete or parser.root_count != 1 or parser.root_closed != 1
            or parser.vert_mod_count != 1 or parser.vert_mod_closed != 1):
        return None, {"reason": "学员端单元 HTML 结构不完整。"}
    return parser.children, None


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


def _new_children(index: dict[str, Any], unit: dict[str, Any], before: list[str],
                  records: dict[str, Any]) -> list[str] | None:
    current = unit["children"]
    old_now = [child for child in current if child in before]
    if len(before) != len(set(before)) or set(old_now) != set(before):
        return None
    summaries = [child for child in before if child in index and index[child]["name"].strip() == "本节要点"]
    if len(summaries) == 1:
        old_now = [child for child in old_now if child != summaries[0]]
        original = [child for child in before if child != summaries[0]]
    else:
        original = before
    if old_now != original:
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


def _analysis_input(analysis: dict[str, Any]) -> dict[str, Any]:
    """Provide the planner the full learning content without repeating raw source XML."""
    question_fields = ("id", "source_locator", "source_vertical", "response_index", "prompt", "options", "solution", "source_reconciliation")
    return {key: analysis[key] for key in ("identity", "studio", "runtime", "incomplete", "incomplete_reasons", "training", "inventory", "source_fingerprint")} | {
        "questions": [{key: question[key] for key in question_fields} for question in analysis["questions"]],
        "raw_source_files": ["mcp-runtime.json", "source-questions.json"],
    }


def _move_unique_summary_to_end(identity: CourseIdentity, studio: Any, locator: str,
                                index: dict[str, dict[str, Any]]) -> dict[str, Any]:
    children = index[locator]["children"]
    summaries = [child for child in children if index[child]["name"].strip() == "本节要点"]
    if len(summaries) != 1:
        reason = "未找到本节要点" if not summaries else "本节要点不唯一"
        return {"status": "skipped", "reason": reason, "changed": False}

    summary = summaries[0]
    desired = [child for child in children if child != summary] + [summary]
    if desired == children:
        return {"status": "complete", "reason": "", "changed": False}

    try:
        studio.reorder_children(locator, desired)
    except Exception:
        pass
    try:
        after = _index_tree(studio.get_course_structure(identity["course_id"]), identity["course_id"])
        confirmed = after[locator]["children"] == desired
    except Exception as exc:
        result = {"status": "unconfirmed", "reason": "本节要点回读失败", "changed": True}
        if isinstance(exc, WorkflowError):
            result.update({"error": exc.code, "reason": exc.message})
        return result
    return {"status": "complete" if confirmed else "unconfirmed",
            "reason": "" if confirmed else "本节要点顺序未确认", "changed": True}


def _order_summaries(identity: CourseIdentity, studio: Any) -> tuple[list[dict[str, Any]], list[str]]:
    course_id = identity["course_id"]
    current = _index_tree(studio.get_course_structure(course_id), course_id)
    units = [node for node in current.values() if node["category"] == "vertical" and node["name"].strip() == "赋能内容"]
    results, publish = [], []
    for unit in units:
        locator = unit["id"]
        siblings = [node for node in units if node["parent"] == unit["parent"]]
        if len(siblings) != 1:
            results.append({"vertical": locator, "status": "skipped", "reason": "目标赋能内容单元无法唯一定位"})
            continue
        try:
            current = _index_tree(studio.get_course_structure(course_id), course_id)
            summary_result = _move_unique_summary_to_end(identity, studio, locator, current)
            if summary_result["changed"]:
                publish.append(locator)
            entry = {"vertical": locator, "status": summary_result["status"]}
            if summary_result["reason"]:
                entry["reason"] = ("本节要点缺失或不唯一" if summary_result["status"] == "skipped"
                                    else summary_result["reason"])
            if summary_result.get("error"):
                entry["error"] = summary_result["error"]
            results.append(entry)
        except Exception as exc:
            entry = {"vertical": locator, "status": "unconfirmed", "reason": "本节要点回读失败"}
            if isinstance(exc, WorkflowError):
                entry.update({"error": exc.code, "reason": exc.message})
            results.append(entry)
    return results, publish


def _apply_interaction(identity: CourseIdentity, studio: Any, item: dict[str, Any],
                       path: Path, records: dict[str, Any]) -> dict[str, Any]:
    course_id = identity["course_id"]
    index = _index_tree(studio.get_course_structure(course_id), course_id)
    unit = index.get(item["vertical"])
    section = index.get(item["section"])
    matches = [n for n in index.values() if n["category"] == "vertical" and n["parent"] == item["section"] and n["name"].strip() == "赋能内容"]
    if not unit or not section or section["category"] != "sequential" or unit["parent"] != section["id"] or len(matches) != 1 or matches[0]["id"] != unit["id"]:
        return {"id": item["id"], "status": "skipped", "reason": "目标赋能内容单元无法唯一定位"}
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
    current = _index_tree(studio.get_course_structure(course_id), course_id)
    summary_result = _move_unique_summary_to_end(identity, studio, unit["id"], current)
    _record(path, records, item["id"], {"status": "configured", "signature": signature,
                                        "vertical": unit["id"], "locator": locator})
    return {"id": item["id"], "locator": locator, "vertical": unit["id"], "status": "complete",
            "summary": summary_result["status"], "summary_reason": summary_result["reason"]}


def _training_unit_report(identity: CourseIdentity, studio: Any, units: list[dict[str, Any]],
                          deletions: list[dict[str, Any]], known_deleted: set[str]) -> tuple[list[str], list[str], dict[str, str] | None]:
    """Report retained and uncertain original units from the final Studio structure."""
    try:
        current = _index_tree(studio.get_course_structure(identity["course_id"]), identity["course_id"])
    except WorkflowError as exc:
        return [], [unit["id"] for unit in units], {"error": exc.code, "reason": exc.message}
    except Exception:
        return [], [unit["id"] for unit in units], {"error": "studio_error", "reason": "原单元最终状态无法回读。"}
    deletion_status = {item.get("vertical"): item.get("status") for item in deletions}
    preserved, unconfirmed = [], []
    for unit in units:
        locator = unit["id"]
        actual = current.get(locator)
        outcome = deletion_status.get(locator)
        if actual is None:
            if outcome != "complete" and locator not in known_deleted:
                unconfirmed.append(locator)
        elif (locator in known_deleted or outcome in {"complete", "unconfirmed"}
              or any(actual.get(key) != unit.get(key) for key in ("category", "parent", "name", "children"))):
            unconfirmed.append(locator)
        else:
            preserved.append(locator)
    return preserved, unconfirmed, None


def _published_target_status(live: dict[str, dict[str, Any]], published: dict[str, dict[str, Any]],
                             locator: str, rendered_children: list[str] | None = None) -> str:
    saved = live.get(locator)
    if not saved:
        return "unconfirmed"
    if (saved["category"] == "vertical" and saved["children_known"] and rendered_children is not None
            and rendered_children != saved["children"]):
        return "failed"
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
    flags_failed = public.get("published") is False or public.get("has_changes") is True
    flags_complete = public.get("published") is True and public.get("has_changes") is False
    if flags_failed:
        return "failed"
    if not flags_complete:
        return "unconfirmed"
    if not saved["children_known"]:
        return "unconfirmed"
    if saved["category"] == "vertical":
        return "complete" if rendered_children is not None else "unconfirmed"
    if saved["category"] == "sequential" and public["children_known"]:
        return "complete" if public["children"] == saved["children"] else "failed"
    return "complete"


def _publish_and_verify(identity: CourseIdentity, studio: Any, live: dict[str, dict[str, Any]],
                        publishers: dict[str, Any]) -> dict[str, Any]:
    attempts = {locator: 0 for locator in publishers}
    errors: dict[str, Any] = {}

    def read_publication() -> dict[str, dict[str, Any]]:
        return _index_tree(studio.get_course_publication_structure(identity["course_id"]),
                           identity["course_id"], publication=True)

    def read_states(published: dict[str, dict[str, Any]]) -> tuple[dict[str, str], dict[str, dict[str, str]]]:
        states = {}
        read_errors = {}
        for locator in publishers:
            saved = live.get(locator)
            if saved and saved["category"] == "vertical":
                rendered, read_error = _rendered_children(studio, identity, locator)
                if read_error:
                    read_errors[locator] = read_error
            else:
                rendered = None
            states[locator] = _published_target_status(live, published, locator, rendered)
        return states, read_errors

    def result_with_read_errors(result: dict[str, Any], read_errors: dict[str, dict[str, str]]) -> dict[str, Any]:
        if (len(read_errors) == 1 and result.get("status") == "unconfirmed"
                and not result.get("error") and not result.get("errors")):
            result.update(next(iter(read_errors.values())))
        elif read_errors:
            errors = result.get("errors")
            result["errors"] = {**(errors if isinstance(errors, dict) else {}), **read_errors}
        return result

    try:
        published = read_publication()
    except Exception as exc:
        result = {"status": "unconfirmed", "attempts": attempts, "reason": "发布状态回读失败"}
        if isinstance(exc, WorkflowError):
            result.update({"error": exc.code, "reason": exc.message})
        return result

    states, read_errors = read_states(published)
    if all(state == "complete" for state in states.values()):
        return {"status": "complete", "attempts": attempts}
    pending = [locator for locator, state in states.items() if state == "failed"]
    if (not pending and any(not live.get(locator) or not live[locator]["children_known"]
                            for locator in publishers)):
        return result_with_read_errors({"status": "unconfirmed", "attempts": attempts,
                                        "reason": "Studio 当前大纲未返回可核对的组件子级"}, read_errors)
    if not pending:
        return result_with_read_errors({"status": "unconfirmed", "attempts": attempts,
                                        "reason": "发布状态或学员端组件顺序无法确认"}, read_errors)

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
            result = {"status": "unconfirmed", "attempts": attempts, "reason": "发布状态回读失败"}
            if isinstance(exc, WorkflowError):
                result.update({"error": exc.code, "reason": exc.message})
            return result

        states, read_errors = read_states(published)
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
                      "reason": "发布状态或组件顺序无法确认" if uncertain else "发布回读仍显示组件缺失或未发布"}
            final_errors = {locator: error for locator, error in errors.items()
                            if states.get(locator) != "complete"}
            if len(final_errors) == 1:
                locator, error = next(iter(final_errors.items()))
                if isinstance(error, WorkflowError):
                    result.update({"error": error.code, "reason": error.message})
            elif final_errors:
                result["errors"] = {locator: {"error": error.code, "reason": error.message}
                                    if isinstance(error, WorkflowError) else {"reason": "发布请求失败"}
                                    for locator, error in final_errors.items()}
            return result_with_read_errors(result, read_errors)

    return {"status": "unconfirmed", "attempts": attempts, "reason": "发布状态无法确认"}


def run_course(course_url: str, *, mcp: Any, studio: Any, analyze: Any, work_root: Path,
               decide: Any = None, now: Any = None) -> dict[str, Any]:
    """Run the public course workflow with host MCP, Studio, planning and clock adapters."""
    now = now or (lambda: datetime.now(timezone.utc))
    try:
        identity = course_identity(course_url)
        directory = _course_dir(Path(work_root), identity)
        directory.mkdir(parents=True, exist_ok=True)
        actions_path = directory / "actions.json"
        actions = _load_json(actions_path, {})
        previous_plan = _load_json(directory / "plan.json", {})
        gate_path = directory / "question-gate.json"
        gate = _load_json(gate_path, {})
        if gate.get("waiting_until") and now() < datetime.fromisoformat(gate["waiting_until"]):
            return {"status": "waiting_for_refresh", "retry_at": gate["waiting_until"], "message": QUESTION_MESSAGE}
        if not isinstance(actions, dict) or actions and not isinstance(previous_plan.get("analysis") if isinstance(previous_plan, dict) else None, dict):
            raise WorkflowError("invalid_checkpoint", "已有操作记录缺少对应的已保存方案，无法安全续跑。")
        analysis = _collect(identity, mcp, studio, actions, previous_plan, actions_path)
        incomplete = bool(analysis["incomplete"])
        no_questions = not analysis["questions"] and not incomplete
        skip_exam = incomplete or no_questions
        if skip_exam:
            context = {"message": QUESTION_MESSAGE, "incomplete": analysis["incomplete"],
                       "incomplete_reasons": analysis["incomplete_reasons"],
                       "no_questions": no_questions, "refresh_is_not_guaranteed": True}
            gate_data = {"course_id": identity["course_id"], "training": [x["id"] for x in analysis["training"]],
                         "questions": analysis["questions"], "incomplete": analysis["incomplete"]}
            gate_signature = hashlib.sha256(json.dumps(gate_data, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
            if gate.get("decision") == "continue" and gate.get("signature") == gate_signature:
                choice = "continue"
            else:
                choice = decide(context) if decide else None
            if choice == "wait":
                retry_at = now() + timedelta(hours=1)
                _atomic_json(gate_path, {"waiting_until": retry_at.isoformat()})
                return {"status": "waiting_for_refresh", "retry_at": retry_at.isoformat(), **context}
            if choice != "continue":
                return {"status": "needs_question_decision", **context}
            _atomic_json(gate_path, {"decision": "continue", "signature": gate_signature})
        else:
            _atomic_json(gate_path, {})
        _atomic_json(directory / "analysis-input.json", _analysis_input(analysis))
        if not analysis.get("migration_resumed"):
            _atomic_json(directory / "source-questions.json", {"questions": analysis["questions"], "incomplete": analysis["incomplete"]})
        proposed = analyze(analysis) if analyze else None
        if proposed is None:
            return {"status": "analysis_required", "work_dir": str(directory), "message": "课程资料已核对，等待教学分析方案。"}
        interactions, exam = _plan(analysis, proposed, skip_exam)
        _validate_resume(interactions, previous_plan, actions)
        _atomic_json(directory / "plan.json", {"analysis": proposed, "exam": exam})

        from .exam import apply_exam

        try:
            exam_result = apply_exam(identity, studio, directory, analysis, exam, no_questions=no_questions)
        except Exception as exc:
            exam_result = {**exam, "status": "unconfirmed", "reason": "考试处理或回读失败", "deletions": []}
            if isinstance(exc, WorkflowError):
                exam_result.update({"error": exc.code, "reason": exc.message})

        def apply(item: dict[str, Any]) -> dict[str, Any]:
            try:
                return _apply_interaction(identity, studio, item, actions_path, actions)
            except Exception as exc:
                record = actions.get(item["id"])
                status = "unconfirmed" if isinstance(record, dict) and record.get("status") in {"creating", "created", "configured"} else "failed"
                result = {"id": item["id"], "vertical": item["vertical"], "status": status,
                          "reason": "互动处理或回读失败"}
                if isinstance(exc, WorkflowError):
                    result.update({"error": exc.code, "reason": exc.message})
                return result

        components = [apply(item) for item in interactions]
        for index, component in enumerate(components):
            if component["status"] == "failed" or component.get("summary") == "unconfirmed":
                components[index] = apply(interactions[index])
        if (exam_result["status"] == "failed"
                or any(item.get("status") == "failed" for item in exam_result.get("deletions", []))):
            try:
                exam_result = apply_exam(identity, studio, directory, analysis, exam, no_questions=no_questions)
            except Exception:
                exam_result.update({"status": "unconfirmed", "reason": "考试重试后的状态无法确认"})
        try:
            summaries, reordered = _order_summaries(identity, studio)
        except Exception:
            summaries, reordered = [{"status": "unconfirmed", "reason": "要点顺序无法回读"}], []
        publications = []
        targets_to_publish = [x.get("vertical") for x in components if x.get("vertical")] + reordered
        for vertical in dict.fromkeys(targets_to_publish):
            try:
                tree = _index_tree(studio.get_course_structure(identity["course_id"]), identity["course_id"])
                targets = [item for item in interactions if item["vertical"] == vertical]
                unit = tree.get(vertical)
                if not unit or unit["category"] != "vertical" or any(unit["parent"] != item["section"] for item in targets):
                    publications.append({"vertical": vertical, "status": "skipped", "reason": "目标单元无法确认"})
                    continue
                siblings = [node for node in tree.values() if node["category"] == "vertical" and node["parent"] == unit["parent"] and node["name"].strip() == "赋能内容"]
                if len(siblings) != 1 or siblings[0]["id"] != vertical:
                    publications.append({"vertical": vertical, "status": "skipped", "reason": "目标单元无法唯一定位"})
                    continue
                verified = _publish_and_verify(identity, studio, tree,
                                               {vertical: lambda: studio.publish_vertical(vertical)})
                entry = {"vertical": vertical, "status": verified["status"],
                         "attempts": verified["attempts"].get(vertical, 0)}
                for key in ("error", "reason", "errors"):
                    if key in verified:
                        entry[key] = verified[key]
                publications.append(entry)
            except Exception as exc:
                entry = {"vertical": vertical, "status": "unconfirmed", "reason": "发布状态回读失败"}
                if isinstance(exc, WorkflowError):
                    entry.update({"error": exc.code, "reason": exc.message})
                publications.append(entry)
        if exam_result.get("vertical"):
            vertical, section = exam_result["vertical"], exam_result.get("section")
            try:
                tree = _index_tree(studio.get_course_structure(identity["course_id"]), identity["course_id"])
                if (not section or vertical not in tree or section not in tree
                        or tree[vertical]["category"] != "vertical" or tree[vertical]["parent"] != section
                        or tree[section]["category"] != "sequential"):
                    entry = {"vertical": vertical, "section": section, "status": "unconfirmed",
                             "kind": "exam", "reason": "考试发布目标无法唯一确认"}
                else:
                    verified = _publish_and_verify(identity, studio, tree, {
                        vertical: lambda: studio.publish_vertical(vertical),
                        section: lambda: studio.publish_sequential(section),
                    })
                    entry = {"vertical": vertical, "section": section, "status": verified["status"],
                             "kind": "exam", "attempts": verified["attempts"]}
                    for key in ("error", "reason", "errors"):
                        if key in verified:
                            entry[key] = verified[key]
            except Exception as exc:
                entry = {"vertical": vertical, "section": section, "status": "unconfirmed", "kind": "exam",
                         "reason": "考试发布状态回读失败"}
                if isinstance(exc, WorkflowError):
                    entry.update({"error": exc.code, "reason": exc.message})
            publications.append(entry)
        if "grading_before" in exam_result:
            try:
                exam_result["grading_after"] = studio.get_grading_settings(identity["course_id"])
                if exam_result["grading_after"] != exam_result["grading_before"]:
                    exam_result.update({"status": "unconfirmed", "reason": "最终评分配置与改造前不一致。"})
            except Exception:
                exam_result.update({"status": "unconfirmed", "reason": "最终评分配置无法回读。"})
        preserved, unconfirmed, unit_read_error = _training_unit_report(identity, studio, analysis["training"],
                                                                        exam_result.get("deletions", []),
                                                                        set(analysis.get("migration_deleted", [])))
        for locator, detail in analysis["incomplete_reasons"].items():
            if detail.get("error") == "original_unit_unconfirmed":
                if locator in preserved:
                    preserved.remove(locator)
                if locator not in unconfirmed:
                    unconfirmed.append(locator)
        exam_result["preserved_units"] = preserved
        exam_result["unconfirmed_units"] = unconfirmed
        if unit_read_error:
            exam_result["unit_read_error"] = unit_read_error
        if (unconfirmed or unit_read_error) and exam_result.get("status") in {"complete", "skipped"}:
            exam_result.update({"status": "unconfirmed", **(unit_read_error or {"reason": "原在线训战的最终状态无法确认。"})})
        exam_incomplete = (exam_result.get("status") in {"failed", "unconfirmed", "partial"}
                           or exam_result.get("status") == "skipped" and not exam.get("skipped"))
        status = "complete" if (not exam_incomplete
                                and all(x["status"] == "complete" and x.get("summary", "complete") == "complete" for x in components + publications + summaries)) else "partial"
        result = {"status": status, "course_id": identity["course_id"], "components": components,
                  "publications": publications, "summaries": summaries, "exam": exam_result, "work_dir": str(directory),
                  "learner_view": "unconfirmed"}
        _atomic_json(directory / "result.json", result)
        return result
    except WorkflowError as exc:
        return {"status": "failed", "error": exc.code, "message": exc.message}
