from __future__ import annotations

import copy
import hashlib
import json
import xml.etree.ElementTree as ET
from collections import defaultdict
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .course_polish import WorkflowError, _atomic_json, _index_tree, _load_json, _question_records

if TYPE_CHECKING:
    from .course_polish import CourseIdentity


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')).hexdigest()


def _snapshot_path(directory: Path) -> Path:
    return directory / 'migration-snapshot.json'


def _action_path(directory: Path) -> Path:
    return directory / 'exam-actions.json'


def load_migration(directory: Path, identity: CourseIdentity) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    snapshot = _load_json(_snapshot_path(directory), None)
    actions = _load_json(_action_path(directory), {})
    if snapshot is None:
        if actions:
            raise WorkflowError('invalid_checkpoint', '考试操作记录缺少原始题库快照。')
        return None, actions
    if (not isinstance(snapshot, dict) or snapshot.get('identity') != identity or not isinstance(actions, dict)
            or actions.get('snapshot_digest') != _digest(snapshot)):
        raise WorkflowError('invalid_checkpoint', '考试快照或操作记录无法核验，不能安全续跑。')
    return snapshot, actions


def _checkpoint(directory: Path, actions: dict[str, Any]) -> None:
    _atomic_json(_action_path(directory), actions)


def _restore_order(original: list[str], current: list[str], missing: set[str]) -> list[str]:
    result = list(current)
    for i, locator in enumerate(original):
        if locator not in missing or locator in result:
            continue
        next_item = next((item for item in original[i + 1:] if item in result), None)
        if next_item is not None:
            result.insert(result.index(next_item), locator)
            continue
        previous = next((item for item in reversed(original[:i]) if item in result), None)
        result.insert(result.index(previous) + 1 if previous is not None else 0, locator)
    return result


def reconcile_snapshot(live: dict[str, dict[str, Any]], runtime: dict[str, Any],
                       snapshot: dict[str, Any], actions: dict[str, Any]) -> tuple[dict[str, dict[str, Any]], dict[str, Any], set[str], set[str]]:
    original = snapshot.get("studio")
    original_runtime = snapshot.get("runtime")
    units = snapshot.get("training")
    if not isinstance(original, dict) or not isinstance(original_runtime, dict) or not isinstance(units, list):
        raise WorkflowError("invalid_checkpoint", "原始课程快照不完整，不能安全续跑。")
    for source in (runtime, original_runtime):
        chapters = source.get("chapters")
        if (not isinstance(chapters, list) or any(not isinstance(c, dict) or not isinstance(c.get("sections"), list)
                or any(not isinstance(s, dict) or not isinstance(s.get("verticals"), list)
                       or any(not isinstance(v, dict) for v in s["verticals"]) for s in c["sections"]) for c in chapters)):
            raise WorkflowError("source_mismatch", "实时课程容器结构不完整。")
    owned = set()
    for record in actions.get("nodes", {}).values():
        if not isinstance(record, dict) or not isinstance(record.get("locator"), str):
            continue
        locator = record["locator"]
        actual = live.get(locator)
        if not actual or any(actual.get(k) != record.get(k) for k in ("parent", "category", "name")):
            raise WorkflowError("invalid_checkpoint", "已记录的考试组件无法与当前结构对账。")
        owned.add(locator)
    for record in actions.get("nodes", {}).values():
        if (not isinstance(record, dict) or record.get("locator")
                or record.get("status") not in {"creating", "unconfirmed"}):
            continue
        parent, before = record.get("parent"), record.get("before")
        if parent not in live or not isinstance(before, list):
            continue
        children = live[parent]["children"]
        added = [child for child in children if child not in before and child not in owned]
        if ([child for child in children if child in before] == before and len(added) == 1
                and live[added[0]]["category"] == record.get("category")
                and live[added[0]]["name"] == record.get("name")):
            pending = [added[0]]
            while pending:
                locator = pending.pop()
                owned.add(locator)
                pending.extend(live[locator]["children"])
    for locator in owned:
        if any(child not in owned for child in live[locator]["children"]):
            raise WorkflowError("invalid_checkpoint", "考试结构存在无法归属的新增组件。")
    deleted, unconfirmed = set(), set()
    for unit in units:
        if not isinstance(unit, dict) or unit.get("id") not in original:
            raise WorkflowError("invalid_checkpoint", "原始在线训战快照无效。")
        locator = unit["id"]
        record = actions.get("deletions", {}).get(locator)
        if locator not in live:
            if (isinstance(record, dict) and record.get("status") in {"deleting", "deleted"}
                    and record.get("parent") == unit.get("parent") and record.get("children") == unit.get("children")):
                deleted.add(locator)
            else:
                unconfirmed.add(locator)
        elif isinstance(record, dict) and record.get("status") == "deleted":
            unconfirmed.add(locator)
    restored_units = deleted | unconfirmed
    restore_nodes = set()
    for locator in restored_units:
        pending = [locator]
        while pending:
            child = pending.pop()
            if child not in original:
                raise WorkflowError("invalid_checkpoint", "原始在线训战子树不完整。")
            restore_nodes.add(child)
            pending.extend(original[child]["children"])
    virtual = {}
    for locator, node in original.items():
        if locator in restore_nodes:
            virtual[locator] = copy.deepcopy(node)
        elif locator in live and locator not in owned:
            virtual[locator] = copy.deepcopy(live[locator])
    for locator, node in live.items():
        if locator not in virtual and locator not in owned:
            virtual[locator] = copy.deepcopy(node)
    for locator, node in virtual.items():
        if locator in restore_nodes:
            continue
        children = [child for child in node["children"] if child not in owned]
        prior = original.get(locator, {}).get("children", [])
        node["children"] = _restore_order(prior, children, restored_units)
    old_verticals = {}
    for chapter in original_runtime.get("chapters", []):
        for section in chapter.get("sections", []):
            for vertical in section.get("verticals", []):
                old_verticals[vertical.get("block_location")] = (section.get("block_location"), vertical)
    clean_runtime = copy.deepcopy(runtime)
    for chapter in clean_runtime.get("chapters", []):
        chapter["sections"] = [section for section in chapter.get("sections", []) if section.get("block_location") not in owned]
        for section in chapter["sections"]:
            section_id = section.get("block_location")
            verticals = section.get("verticals", [])
            verticals = [v for v in verticals if v.get("block_location") not in restored_units and v.get("block_location") not in owned]
            original_section = next((s for c in original_runtime.get("chapters", []) for s in c.get("sections", [])
                                     if s.get("block_location") == section_id), None)
            if original_section:
                old_ids = [v.get("block_location") for v in original_section.get("verticals", [])]
                by_id = {v.get("block_location"): v for v in verticals}
                for locator in restored_units:
                    if locator in old_verticals and old_verticals[locator][0] == section_id:
                        by_id[locator] = copy.deepcopy(old_verticals[locator][1])
                order = _restore_order(old_ids, [v.get("block_location") for v in verticals], restored_units)
                verticals = [by_id[item] for item in order]
            section["verticals"] = verticals
    return virtual, clean_runtime, deleted, unconfirmed


def _source_payload(question: dict[str, Any], group: list[dict[str, Any]]) -> str:
    data = question.get('source_xml')
    if not isinstance(data, str):
        raise ValueError('原题 XML 不可读取')
    root = ET.fromstring(data)
    if root.tag != 'problem':
        raise ValueError('原题不是可验证的 problem 格式')
    responses = [e for e in root.iter() if isinstance(e.tag, str) and e.tag.endswith('response')]
    if len(responses) != len(group) or len(group) == 0:
        raise ValueError('原题组件包含不能可靠迁移的其他答题字段')
    changed = False
    for response in responses:
        if response.tag not in {'multiplechoiceresponse', 'choiceresponse'}:
            raise ValueError('原题包含不能可靠计分的答题类型')
        inputs = [e for e in response.iter() if e.tag in {'choicegroup', 'checkboxgroup', 'radiogroup'}]
        if len(inputs) != 1:
            raise ValueError('原题答题字段不能唯一确认')
        points = inputs[0].get('points')
        if points is not None:
            try:
                if float(points) != 1:
                    inputs[0].set('points', '1')
                    changed = True
            except ValueError as exc:
                raise ValueError('原题分值无法核验') from exc
        for element in response.iter():
            if element is not inputs[0] and 'points' in element.attrib:
                raise ValueError('原题包含无法确认的额外分值设置')
    return ET.tostring(root, encoding='unicode') if changed else data


def _matches_problem(block: Any, source_xml: str, expected: list[dict[str, Any]]) -> bool:
    if not isinstance(block, dict) or not isinstance(block.get('data'), str):
        return False
    try:
        if ET.canonicalize(block['data']) != ET.canonicalize(source_xml):
            return False
        current = _question_records(block, str(block.get('id', 'readback')), 'readback')
        if len(current) != len(expected):
            return False
        for actual, original in zip(current, expected):
            if any(actual.get(k) != original.get(k) for k in ('prompt', 'options', 'solution')):
                return False
        root = ET.fromstring(block['data'])
        responses = [e for e in root.iter() if isinstance(e.tag, str) and e.tag.endswith('response')]
        if len(responses) != len(expected):
            return False
        for response in responses:
            inputs = [e for e in response.iter() if e.tag in {'choicegroup', 'checkboxgroup', 'radiogroup'}]
            if len(inputs) != 1 or float(inputs[0].get('points', '1')) != 1:
                return False
        metadata = block.get('metadata') or {}
        weight = metadata.get('weight')
        if weight not in (None, '') and float(weight) != len(expected):
            return False
        return True
    except (TypeError, ValueError, ET.ParseError):
        return False


def _ensure_exam_node(identity: CourseIdentity, studio: Any, directory: Path, actions: dict[str, Any],
                      key: str, parent: str, category: str, display_name: str) -> tuple[str | None, str]:
    course = identity['course_id']
    record = actions.setdefault('nodes', {}).get(key)
    current = _index_tree(studio.get_course_structure(course), course)
    if isinstance(record, dict) and record.get('locator'):
        locator = record['locator']
        item = current.get(locator)
        if item and item['parent'] == parent and item['category'] == category and item['name'] == display_name:
            return locator, 'complete'
        return None, 'unconfirmed'
    if isinstance(record, dict) and record.get('status') in {'creating', 'unconfirmed'}:
        return None, 'unconfirmed'
    if parent not in current:
        return None, 'unconfirmed'
    if any(current[c]['category'] == category and current[c]['name'].strip() == display_name for c in current[parent]['children']):
        return None, 'unconfirmed'
    record = {'status': 'creating', 'parent': parent, 'category': category,
              'name': display_name, 'before': list(current[parent]['children'])}
    actions['nodes'][key] = record
    _checkpoint(directory, actions)
    try:
        locator = studio.create_exam_block(parent, category, display_name)
    except Exception as exc:
        try:
            observed = _index_tree(studio.get_course_structure(course), course)
            record['after'] = observed.get(parent, {}).get('children')
        except Exception:
            record['after'] = None
        if (isinstance(exc, WorkflowError) and exc.code in {'authentication', 'permission'}
                and record['after'] == record['before']):
            record.update(status='failed', error=exc.code, reason=exc.message)
            _checkpoint(directory, actions)
            return None, 'failed'
        record['status'] = 'unconfirmed'
        _checkpoint(directory, actions)
        return None, 'unconfirmed'
    record.update({'status': 'created', 'locator': locator})
    _checkpoint(directory, actions)
    current = _index_tree(studio.get_course_structure(course), course)
    item = current.get(locator)
    if not item or item['parent'] != parent or item['category'] != category or item['name'] != display_name:
        return None, 'unconfirmed'
    return locator, 'complete'


def _unit_matches_snapshot(studio: Any, current: dict[str, dict[str, Any]], snapshot: dict[str, Any],
                           unit: dict[str, Any]) -> bool:
    original = snapshot["studio"]
    pending = [unit["id"]]
    while pending:
        locator = pending.pop()
        prior, actual = original.get(locator), current.get(locator)
        if not prior or not actual or any(prior.get(k) != actual.get(k) for k in ("id", "parent", "category", "name", "children")):
            return False
        if actual["category"] in {"chapter", "sequential", "vertical"} and not actual["children_known"]:
            return False
        pending.extend(prior["children"])
        if prior["category"] == "problem":
            questions = [q for q in snapshot["questions"] if q.get("source_locator") == locator]
            if not questions:
                return False
            try:
                saved = studio.get_block(locator)
            except Exception:
                return False
            if (not isinstance(saved, dict) or saved.get("data") != questions[0].get("source_xml")
                    or (saved.get("metadata") or {}).get("markdown", "") != questions[0].get("markdown", "")):
                return False
            if {key: (saved.get("metadata") or {}).get(key) for key in ("weight", "max_attempts", "due", "display_name")} != questions[0].get("source_settings"):
                return False
    return True


def _delete_units(identity: CourseIdentity, studio: Any, directory: Path, actions: dict[str, Any],
                  snapshot: dict[str, Any]) -> list[dict[str, Any]]:
    results = []
    course = identity['course_id']
    for unit in snapshot['training']:
        locator = unit['id']
        records = actions.setdefault('deletions', {})
        record = records.get(locator)
        current = _index_tree(studio.get_course_structure(course), course)
        if locator not in current:
            if isinstance(record, dict) and record.get('status') in {'deleting', 'deleted'}:
                record['status'] = 'deleted'
                _checkpoint(directory, actions)
                results.append({'vertical': locator, 'status': 'complete'})
            else:
                results.append({'vertical': locator, 'status': 'unconfirmed', 'reason': '原单元缺失且没有可信删除记录'})
            continue
        item = current[locator]
        if item["category"] == "vertical" and not item["children_known"]:
            results.append({'vertical': locator, 'status': 'unconfirmed', 'reason': '原单元的子组件列表未返回'})
            continue
        if (item['category'] != 'vertical' or item['name'].strip() != '在线训战'
                or item['parent'] != unit['parent'] or item['children'] != unit['children']):
            results.append({'vertical': locator, 'status': 'unconfirmed', 'reason': '原单元结构已变化'})
            continue
        if not _unit_matches_snapshot(studio, current, snapshot, unit):
            results.append({'vertical': locator, 'status': 'unconfirmed', 'reason': '原题或原单元内容与快照不一致'})
            continue
        if isinstance(record, dict) and record.get('status') in {'deleting', 'unconfirmed'}:
            results.append({'vertical': locator, 'status': 'unconfirmed', 'reason': '上次删除结果不确定'})
            continue
        record = {'status': 'deleting', 'parent': unit['parent'], 'children': list(unit['children'])}
        records[locator] = record
        _checkpoint(directory, actions)
        try:
            studio.delete_vertical(locator)
        except Exception as exc:
            if isinstance(exc, WorkflowError) and exc.code in {'authentication', 'permission'}:
                record['status'] = 'failed'
                _checkpoint(directory, actions)
                results.append({'vertical': locator, 'status': 'failed', 'reason': exc.message})
                continue
        current = _index_tree(studio.get_course_structure(course), course)
        if locator not in current:
            record['status'] = 'deleted'
            _checkpoint(directory, actions)
            results.append({'vertical': locator, 'status': 'complete'})
        else:
            record['status'] = 'unconfirmed'
            _checkpoint(directory, actions)
            results.append({'vertical': locator, 'status': 'unconfirmed', 'reason': '删除后仍无法确认状态'})
    return results


def apply_exam(identity: CourseIdentity, studio: Any, directory: Path, analysis: dict[str, Any],
               exam: dict[str, Any], *, no_questions: bool = False) -> dict[str, Any]:
    result = {**exam, 'status': 'skipped', 'question_count': len(exam.get('selected', [])), 'saved_question_count': 0, 'score': 0,
              'grader_type': '通关考试', 'deletions': [], 'problems': []}
    if exam.get('skipped') and not no_questions:
        result['reason'] = '原题未读全或存在性未确认，保留原在线训战'
        return result
    selected = exam.get('selected', [])
    current_index = _index_tree(studio.get_course_structure(identity['course_id']), identity['course_id'])
    summaries = [n for n in current_index.values() if n['category'] == 'chapter' and '总结' in n['name']]
    if selected and len(summaries) != 1:
        result.update(status='skipped', reason='无法唯一定位总结章，保留原在线训战')
        return result
    if selected:
        try:
            grading = studio.get_grading_settings(identity['course_id'])
        except Exception as exc:
            result.update(status='failed', reason='无法读取课程评分配置，保留原在线训战')
            if isinstance(exc, WorkflowError):
                result.update(error=exc.code, reason=exc.message)
            return result
    else:
        grading = None
        result['grading_status'] = 'not_required'
    graders = grading.get('graders') if isinstance(grading, dict) else None
    if selected and (not isinstance(graders, list) or sum(isinstance(g, dict) and g.get('type') == '通关考试' for g in graders) != 1):
        result.update(status='skipped', reason='课程缺少唯一的通关考试评分类别，保留原在线训战')
        return result
    snapshot, actions = load_migration(directory, identity)
    if snapshot is None:
        snapshot = {'version': 1, 'identity': identity, 'studio': analysis['studio'], 'runtime': analysis['runtime'],
                    'questions': analysis['questions'], 'training': analysis['training'], 'incomplete': analysis['incomplete'],
                    'source_fingerprint': analysis['source_fingerprint'], 'grading': grading,
                    'selected': [q['id'] for q in selected], 'excluded': exam.get('excluded', [])}
        _atomic_json(_snapshot_path(directory), snapshot)
        actions = {'snapshot_digest': _digest(snapshot), 'nodes': {}, 'deletions': {}}
        _checkpoint(directory, actions)
    elif ((selected and snapshot.get('grading') != grading)
          or snapshot.get('selected') != [q['id'] for q in selected]
          or snapshot.get('excluded') != exam.get('excluded', [])):
        result.update(status='unconfirmed', reason='评分配置或选题与原始记录不一致，保留原在线训战')
        return result
    if not selected:
        result['deletions'] = _delete_units(identity, studio, directory, actions, snapshot)
        result.update(status='complete' if all(x['status'] == 'complete' for x in result['deletions']) else 'partial',
                      reason='课程无原题' if no_questions else '筛选后没有可用原题')
        return result
    result['grading_before'] = snapshot['grading']
    result['grading_after'] = grading
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for question in selected:
        grouped[question['source_locator']].append(question)
    for locator, group in grouped.items():
        original = [q for q in snapshot['questions'] if q['source_locator'] == locator]
        if {q['id'] for q in group} != {q['id'] for q in original}:
            result.update(status='failed', reason='同一原题组件包含多道题，不能证明选中部分可无损分离')
            return result
        try:
            _source_payload(group[0], group)
        except (ValueError, ET.ParseError) as exc:
            result.update(status='failed', reason=str(exc))
            return result
    section, status = _ensure_exam_node(identity, studio, directory, actions, 'section', summaries[0]['id'], 'sequential', '通关考试')
    if not section:
        result.update(status=status, reason='考试节创建或身份无法确认，保留原在线训战')
        record = actions.get('nodes', {}).get('section', {})
        if record.get('error'):
            result.update(error=record['error'], reason=record.get('reason', result['reason']))
        return result
    result['section'] = section
    section_record = actions['nodes']['section']
    try:
        if studio.get_grader_type(section) != '通关考试':
            if section_record.get('grader_status') in {'setting', 'confirmed'}:
                result.update(status='unconfirmed', reason='已记录的考试评分类别发生变化，保留原在线训战')
                return result
            section_record['grader_status'] = 'setting'
            _checkpoint(directory, actions)
            write_error = None
            try:
                studio.set_grader_type(section, '通关考试')
            except Exception as exc:
                write_error = exc
            if studio.get_grader_type(section) != '通关考试':
                if isinstance(write_error, WorkflowError) and write_error.code in {'authentication', 'permission'}:
                    section_record['grader_status'] = 'failed'
                    _checkpoint(directory, actions)
                    result.update(status='failed', error=write_error.code, reason=write_error.message)
                    return result
                result.update(status='unconfirmed', reason='考试评分类别设置后无法确认，保留原在线训战')
                return result
        if studio.get_grader_type(section) != '通关考试':
            result.update(status='unconfirmed', reason='考试评分类别回读不一致，保留原在线训战')
            return result
        section_record['grader_status'] = 'confirmed'
        _checkpoint(directory, actions)
    except Exception:
        result.update(status='unconfirmed', reason='考试评分类别设置或回读失败，保留原在线训战')
        return result
    vertical, status = _ensure_exam_node(identity, studio, directory, actions, 'vertical', section, 'vertical', '通关考试')
    if not vertical:
        result.update(status=status, reason='考试单元创建或身份无法确认，保留原在线训战')
        record = actions.get('nodes', {}).get('vertical', {})
        if record.get('error'):
            result.update(error=record['error'], reason=record.get('reason', result['reason']))
        return result
    result['vertical'] = vertical
    for i, (source_locator, group) in enumerate(grouped.items(), 1):
        key = 'problem:' + source_locator
        name = f'考试题 {i}'
        problem, status = _ensure_exam_node(identity, studio, directory, actions, key, vertical, 'problem', name)
        if not problem:
            result['problems'].append({'source': source_locator, 'status': status})
            result.update(status=status, reason='考试题创建或身份无法确认，保留原在线训战')
            record = actions.get('nodes', {}).get(key, {})
            if record.get('error'):
                result.update(error=record['error'], reason=record.get('reason', result['reason']))
            return result
        expected = _source_payload(group[0], group)
        record = actions['nodes'][key]
        try:
            saved = studio.get_block(problem)
            if not _matches_problem(saved, expected, group):
                if record.get('configured') or record.get('configuration') == 'saving':
                    result.update(status='unconfirmed', reason='已保存考试题被改动，保留原在线训战')
                    return result
                record['configuration'] = 'saving'
                _checkpoint(directory, actions)
                studio.save_exam_problem(vertical, problem, expected, group[0].get('markdown', ''))
                saved = studio.get_block(problem)
            if not _matches_problem(saved, expected, group):
                result.update(status='failed', reason='考试题内容或分值回读不一致，保留原在线训战')
                return result
        except Exception as exc:
            try:
                saved = studio.get_block(problem)
            except Exception:
                saved = None
            if not _matches_problem(saved, expected, group):
                if isinstance(exc, WorkflowError) and exc.code in {'authentication', 'permission'}:
                    record['configuration'] = 'failed'
                    _checkpoint(directory, actions)
                    result.update(status='failed', error=exc.code, reason=exc.message)
                    return result
                result.update(status='unconfirmed', reason='考试题保存结果无法确认，保留原在线训战')
                return result
        record['configured'] = True
        record['configuration'] = 'confirmed'
        _checkpoint(directory, actions)
        result['problems'].append({'source': source_locator, 'locator': problem, 'status': 'complete', 'score': len(group), 'questions': [q['id'] for q in group]})
        result['saved_question_count'] += len(group)
        result['score'] += len(group)
    try:
        grading_after = studio.get_grading_settings(identity['course_id'])
    except Exception:
        result.update(status='unconfirmed', reason='无法回读评分配置，保留原在线训战')
        return result
    result['grading_after'] = grading_after
    if grading_after != snapshot['grading']:
        result.update(status='unconfirmed', reason='课程评分配置发生变化，保留原在线训战')
        return result
    result['deletions'] = _delete_units(identity, studio, directory, actions, snapshot)
    result['status'] = 'complete' if all(item['status'] == 'complete' for item in result['deletions']) else 'partial'
    return result
