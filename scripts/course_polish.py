from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit, urlunsplit


COURSE_RE = re.compile(r"^course-v1:([A-Za-z0-9._-]+)\+([A-Za-z0-9._-]+)\+([A-Za-z0-9._-]+)$")
BLOCK_RE = re.compile(r"^block-v1:([A-Za-z0-9._-]+)\+([A-Za-z0-9._-]+)\+([A-Za-z0-9._-]+)\+type@([A-Za-z0-9_-]+)\+block@([A-Za-z0-9._-]+)$")
INTERACTIONS = {"poll", "survey", "discussion", "word_cloud", "debate"}
INVENTORY_TYPES = INTERACTIONS | {"edx_sga", "problem", "course_satisfaction"}
KNOWN_NONQUESTION_TYPES = INTERACTIONS | {"html", "video", "audio", "imagesgallery", "edx_sga", "course_satisfaction"}
QUESTION_MESSAGE = "无法获取原课程的习题组件内容"


class WorkflowError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _base(scheme: str, host: str, port: int | None) -> str:
    default = (scheme == "https" and port == 443) or (scheme == "http" and port == 80)
    return urlunsplit((scheme, host + (f":{port}" if port and not default else ""), "", "", ""))


def course_identity(url: str) -> dict[str, str]:
    parsed = urlsplit(url)
    if parsed.scheme not in {"https", "http"} or not parsed.hostname or parsed.username or parsed.password:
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
        os.replace(name, path)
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


def _course_dir(root: Path, identity: dict[str, str]) -> Path:
    name = identity["course_id"].replace(":", "_").replace("+", "_")
    return root / "course-polish" / identity["tenant"] / name


def _children(node: dict[str, Any]) -> list[dict[str, Any]]:
    info = node.get("child_info")
    children = info.get("children") if isinstance(info, dict) else node.get("children")
    if children is None:
        if node.get("has_children"):
            raise WorkflowError("structure_incomplete", "Studio 课程结构的子组件列表不完整。")
        return []
    if not isinstance(children, list) or any(not isinstance(c, dict) for c in children):
        raise WorkflowError("structure_incomplete", "Studio 课程结构的子组件列表无效。")
    return children


def _index_tree(tree: Any, course_id: str) -> dict[str, dict[str, Any]]:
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
        children = _children(node)
        index[locator] = {"id": locator, "parent": parent, "category": category,
                          "name": str(node.get("display_name") or node.get("name") or ""),
                          "children": [c.get("id") or c.get("locator") or c.get("block_location") for c in children],
                          "published": node.get("published"), "has_changes": node.get("has_changes")}
        for child in children:
            visit(child, locator)

    visit(tree, None)
    roots = [node for node in index.values() if node["parent"] is None]
    if len(roots) != 1 or roots[0]["category"] != "course":
        raise WorkflowError("structure_incomplete", "Studio 课程根节点无法确认。")
    return index


def _verify_mcp(identity: dict[str, str], base: Any, runtime: Any, source: Any,
                studio_index: dict[str, dict[str, Any]]) -> None:
    base = _json_value(base)
    if isinstance(base, dict):
        base = base.get("lms_base") or base.get("result")
    if not isinstance(base, str) or _canonical_base(base) != identity["lms_base"]:
        raise WorkflowError("tenant_mismatch", "课程 MCP 的实际 LMS 环境与目标课程不一致。")
    if not isinstance(runtime, dict) or runtime.get("course_id") != identity["course_id"]:
        raise WorkflowError("source_mismatch", "实时课程内容与目标 course key 不一致。")
    if not isinstance(source, dict) or not isinstance(source.get("course_structure"), list):
        raise WorkflowError("source_mismatch", "非实时课程结构无效。")
    stats = source.get("course_info_statistics")
    if not isinstance(stats, dict) or stats.get("course_id") != identity["course_id"]:
        raise WorkflowError("source_mismatch", "非实时课程信息与目标 course key 不一致。")
    pc_link = stats.get("pc_link")
    if (not isinstance(pc_link, str) or _canonical_base(pc_link) != identity["lms_base"]
            or identity["course_id"] not in [unquote(x) for x in urlsplit(pc_link).path.split("/") if x]):
        raise WorkflowError("tenant_mismatch", "非实时课程来源地址与目标环境或课程不一致。")
    source_roots = [n for n in source["course_structure"] if isinstance(n, dict) and n.get("category") == "course"]
    studio_roots = [n for n in studio_index.values() if n["category"] == "course"]
    if len(source_roots) != 1 or source_roots[0].get("block_location") != studio_roots[0]["id"]:
        raise WorkflowError("source_mismatch", "非实时课程根节点与 Studio 不一致。")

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
    teaching = {node["id"] for node in studio_index.values()
                if node["category"] == "vertical" and node["name"].strip() == "赋能内容"}
    if not teaching.issubset(runtime_verticals):
        raise WorkflowError("source_mismatch", "实时课程内容缺少 Studio 中的赋能内容单元。")


def _text(element: ET.Element | None) -> str:
    return " ".join(" ".join(element.itertext()).split()) if element is not None else ""


def _question_records(block: dict[str, Any], locator: str, parent: str) -> list[dict[str, Any]]:
    data = block.get("data")
    if not isinstance(data, str) or not data.strip():
        raise ValueError("empty")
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
                        "markdown": (block.get("metadata") or {}).get("markdown", "")})
    return records


def _collect(identity: dict[str, str], mcp: Any, studio: Any) -> dict[str, Any]:
    course_id, tenant = identity["course_id"], identity["tenant"]
    tree = studio.get_course_structure(course_id)
    index = _index_tree(tree, course_id)
    base = mcp.get_lms_base(tenant)
    runtime = _json_value(mcp.get_runtime_course_content(tenant, course_id))
    source = _json_value(mcp.get_course_structure(tenant, course_id))
    _verify_mcp(identity, base, runtime, source, index)
    training = [n for n in index.values() if n["category"] == "vertical" and n["name"].strip() == "在线训战"]
    questions, incomplete = [], []
    source_nodes: dict[str, list[dict[str, Any]]] = {}
    for entry in source["course_structure"]:
        if isinstance(entry, dict) and isinstance(entry.get("block_location"), str):
            source_nodes.setdefault(entry["block_location"], []).append(entry)
    training_descendants: set[str] = set()
    for unit in training:
        pending = list(unit["children"])
        while pending:
            child = pending.pop(0)
            training_descendants.add(child)
            pending.extend(index[child]["children"])
            if index[child]["category"] != "problem":
                if not index[child]["children"] and index[child]["category"] not in KNOWN_NONQUESTION_TYPES:
                    incomplete.append(child)
                continue
            block = studio.get_block(child)
            if not isinstance(block, dict) or block.get("id", child) != child:
                incomplete.append(child)
                continue
            try:
                candidates = source_nodes.get(child, [])
                reconciliation = "studio_supplied_missing"
                if len(candidates) > 1:
                    reconciliation = "studio_source_ambiguous"
                elif candidates:
                    item = candidates[0]
                    metadata = _json_value(item.get("metadata"))
                    if item.get("category") != "problem" or not isinstance(metadata, dict) or metadata.get("parent") != index[child]["parent"]:
                        reconciliation = "studio_parent_or_type_differs"
                    elif _json_value(item.get("definition")) != block.get("data"):
                        reconciliation = "studio_content_differs"
                    else:
                        reconciliation = "matches"
                for question in _question_records(block, child, unit["id"]):
                    question["source_reconciliation"] = reconciliation
                    questions.append(question)
            except ValueError:
                incomplete.append(child)
    inventory = []
    for block in index.values():
        if block["category"] not in INVENTORY_TYPES:
            continue
        if block["id"] not in training_descendants:
            inventory.append({**block, "saved": studio.get_block(block["id"])})
    stable = {"identity": identity, "studio": index, "runtime": runtime, "source": source,
              "questions": questions, "incomplete": incomplete, "training": training, "inventory": inventory}
    fingerprint = hashlib.sha256(json.dumps(stable, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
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
        if not isinstance(interaction, dict) or interaction.get("type") != "voting":
            raise WorkflowError("invalid_plan", "当前切片只支持明确的投票互动。")
        item_id = interaction.get("id")
        if not isinstance(item_id, str) or not item_id or item_id in ids:
            raise WorkflowError("invalid_plan", "互动标识缺失或重复。")
        ids.add(item_id)
        answers = interaction.get("answers")
        low, high = interaction.get("min_selections"), interaction.get("max_selections")
        if (not all(isinstance(interaction.get(k), str) and interaction[k].strip() for k in ("title", "question", "section", "vertical", "basis"))
                or not isinstance(answers, list) or len(answers) < 2 or any(not isinstance(a, str) or not a.strip() for a in answers)
                or type(low) is not int or type(high) is not int or not 1 <= low <= high <= len(answers)):
            raise WorkflowError("invalid_plan", "投票文案、选项或选择范围不完整。")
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


def _record(path: Path, records: dict[str, Any], key: str, value: dict[str, Any]) -> None:
    records[key] = value
    _atomic_json(path, records)


def _analysis_input(analysis: dict[str, Any]) -> dict[str, Any]:
    """Provide the planner the full learning content without repeating raw source XML."""
    question_fields = ("id", "source_locator", "source_vertical", "response_index", "prompt", "options", "solution", "source_reconciliation")
    return {key: analysis[key] for key in ("identity", "studio", "runtime", "incomplete", "training", "inventory", "source_fingerprint")} | {
        "questions": [{key: question[key] for key in question_fields} for question in analysis["questions"]],
        "raw_source_files": ["mcp-runtime.json", "mcp-structure.json", "source-questions.json"],
    }


def _apply_poll(identity: dict[str, str], studio: Any, item: dict[str, Any],
                path: Path, records: dict[str, Any]) -> dict[str, Any]:
    course_id = identity["course_id"]
    index = _index_tree(studio.get_course_structure(course_id), course_id)
    unit = index.get(item["vertical"])
    section = index.get(item["section"])
    matches = [n for n in index.values() if n["category"] == "vertical" and n["parent"] == item["section"] and n["name"].strip() == "赋能内容"]
    if not unit or not section or section["category"] != "sequential" or unit["parent"] != section["id"] or len(matches) != 1 or matches[0]["id"] != unit["id"]:
        return {"id": item["id"], "status": "skipped", "reason": "目标赋能内容单元无法唯一定位"}
    expected = _poll_fields(item)
    signature = hashlib.sha256(json.dumps({"unit": unit["id"], "fields": expected}, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
    old = records.get(item["id"])
    if old and old.get("signature") != signature:
        return {"id": item["id"], "vertical": unit["id"], "status": "unconfirmed", "reason": "互动方案与已有操作记录不一致"}
    locator = old.get("locator") if isinstance(old, dict) else None
    if old and not locator:
        if old.get("status") == "rejected" and old.get("before") == unit["children"]:
            old = None
        elif old.get("status") == "creating" and isinstance(old.get("before"), list):
            before = old["before"]
            current = unit["children"]
            added = [c for c in current if c not in before]
            if ([c for c in current if c in before] == before and len(added) == 1
                    and index[added[0]]["category"] == "poll" and _poll_matches(studio.get_block(added[0]), expected)):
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
            locator = studio.create_block(unit["id"], "poll")
        except Exception as exc:
            if isinstance(exc, WorkflowError) and exc.code in {"authentication", "permission"}:
                checkpoint["status"] = "rejected"
                _record(path, records, item["id"], checkpoint)
                return {"id": item["id"], "vertical": unit["id"], "status": "failed", "error": exc.code, "reason": exc.message}
            current = _index_tree(studio.get_course_structure(course_id), course_id)
            children = current[unit["id"]]["children"]
            added = [c for c in children if c not in before]
            if ([c for c in children if c in before] == before and len(added) == 1
                    and current[added[0]]["category"] == "poll" and _poll_matches(studio.get_block(added[0]), expected)):
                locator = added[0]
            else:
                return {"id": item["id"], "vertical": unit["id"], "status": "unconfirmed", "reason": "创建结果不确定，已回读且未重复创建"}
        checkpoint.update({"status": "created", "locator": locator})
        _record(path, records, item["id"], checkpoint)
    current = _index_tree(studio.get_course_structure(course_id), course_id)
    if locator not in current or current[locator]["parent"] != unit["id"] or current[locator]["category"] != "poll":
        return {"id": item["id"], "vertical": unit["id"], "status": "unconfirmed", "reason": "已记录组件不在预期单元中"}
    try:
        if not _poll_matches(studio.get_block(locator), expected):
            studio.configure_poll(unit["id"], locator, expected)
    except Exception as exc:
        if not _poll_matches(studio.get_block(locator), expected):
            result = {"id": item["id"], "vertical": unit["id"], "locator": locator, "status": "failed", "reason": "投票配置未确认"}
            if isinstance(exc, WorkflowError):
                result.update({"error": exc.code, "reason": exc.message})
            return result
    if not _poll_matches(studio.get_block(locator), expected):
        return {"id": item["id"], "vertical": unit["id"], "locator": locator, "status": "failed", "reason": "投票保存内容与方案不一致"}
    current = _index_tree(studio.get_course_structure(course_id), course_id)
    children = current[unit["id"]]["children"]
    summaries = [c for c in children if current[c]["name"].strip() == "本节要点"]
    summary_status = "skipped"
    if len(summaries) == 1:
        summary = summaries[0]
        order = [c for c in children if c != summary] + [summary]
        if order != children:
            try:
                studio.reorder_children(unit["id"], order)
            except Exception:
                pass
        after = _index_tree(studio.get_course_structure(course_id), course_id)
        summary_status = "complete" if after[unit["id"]]["children"] == order else "unconfirmed"
    _record(path, records, item["id"], {"status": "configured", "signature": signature,
                                        "vertical": unit["id"], "locator": locator})
    return {"id": item["id"], "locator": locator, "vertical": unit["id"], "status": "complete", "summary": summary_status}


def run_course(course_url: str, *, mcp: Any, studio: Any, analyze: Any, work_root: Path,
               decide: Any = None, now: Any = None) -> dict[str, Any]:
    """Run the public course workflow with host MCP, Studio, planning and clock adapters."""
    now = now or (lambda: datetime.now(timezone.utc))
    try:
        identity = course_identity(course_url)
        directory = _course_dir(Path(work_root), identity)
        directory.mkdir(parents=True, exist_ok=True)
        gate_path = directory / "question-gate.json"
        gate = _load_json(gate_path, {})
        if gate.get("waiting_until") and now() < datetime.fromisoformat(gate["waiting_until"]):
            return {"status": "waiting_for_refresh", "retry_at": gate["waiting_until"], "message": QUESTION_MESSAGE}
        analysis = _collect(identity, mcp, studio)
        incomplete = bool(analysis["incomplete"])
        no_questions = not analysis["questions"] and not incomplete
        skip_exam = incomplete or no_questions
        if skip_exam:
            context = {"message": QUESTION_MESSAGE, "incomplete": analysis["incomplete"],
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
        _atomic_json(directory / "source-questions.json", {"questions": analysis["questions"], "incomplete": analysis["incomplete"]})
        proposed = analyze(analysis) if analyze else None
        if proposed is None:
            return {"status": "analysis_required", "work_dir": str(directory), "message": "课程资料已核对，等待教学分析方案。"}
        interactions, exam = _plan(analysis, proposed, skip_exam)
        _atomic_json(directory / "plan.json", {"analysis": proposed, "exam": exam})
        actions_path = directory / "actions.json"
        actions = _load_json(actions_path, {})
        components = [_apply_poll(identity, studio, item, actions_path, actions) for item in interactions]
        publications = []
        for vertical in dict.fromkeys(x.get("vertical") for x in components if x.get("vertical")):
            try:
                studio.publish_vertical(vertical)
            except Exception:
                pass
            current = _index_tree(studio.get_course_publication_structure(identity["course_id"]), identity["course_id"])
            state = current.get(vertical, {})
            status = "complete" if state.get("published") is True and state.get("has_changes") is False else "unconfirmed"
            publications.append({"vertical": vertical, "status": status})
        status = "complete" if all(x["status"] == "complete" and x.get("summary", "complete") == "complete" for x in components + publications) else "partial"
        result = {"status": status, "course_id": identity["course_id"], "components": components,
                  "publications": publications, "exam": exam, "work_dir": str(directory),
                  "learner_view": "unconfirmed"}
        _atomic_json(directory / "result.json", result)
        return result
    except WorkflowError as exc:
        return {"status": "failed", "error": exc.code, "message": exc.message}
