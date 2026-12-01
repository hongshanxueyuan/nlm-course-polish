import json
import sys
from pathlib import Path

import pytest

from scripts import nlm_course_polish
from scripts.course_polish import WorkflowError, _course_dir, _index_tree, course_identity, run_course
from scripts.exam import _digest
from tests.test_workflow import COURSE, SECTION, TRAINING, FakeMCP, FakeStudio, PROBLEM, UNIT, URL, analysis_plan


def locate(monkeypatch, capsys, root, url):
    monkeypatch.setattr(sys, 'argv', ['nlm_course_polish', 'locate', url, '--work-root', str(root)])
    assert nlm_course_polish.main() == 0
    return json.loads(capsys.readouterr().out)


def test_course_workspace_separates_similar_keys_and_hosts(monkeypatch, capsys, tmp_path):
    a = locate(monkeypatch, capsys, tmp_path, 'https://studio.uat.firacademy.com/course/course-v1:A_B+C+D')
    b = locate(monkeypatch, capsys, tmp_path, 'https://studio.uat.firacademy.com/course/course-v1:A+B_C+D')
    c = locate(monkeypatch, capsys, tmp_path, 'https://studio.uat.other.firacademy.com/course/course-v1:A_B+C+D')
    assert len({a['work_dir'], b['work_dir'], c['work_dir']}) == 3


def test_legacy_workspace_with_matching_identity_remains_available(monkeypatch, capsys, tmp_path):
    legacy = tmp_path / 'course-polish' / 'uat' / 'course-v1_FIRAx_101_20261101'
    legacy.mkdir(parents=True)
    identity = {'course_id': COURSE, 'tenant': 'uat', 'studio_base': 'https://studio.uat.firacademy.com',
                'lms_base': 'https://courses.uat.firacademy.com'}
    (legacy / 'analysis-input.json').write_text(json.dumps({'identity': identity}), encoding='utf-8')
    (legacy / 'actions.json').write_text('{"saved": {}}', encoding='utf-8')
    result = locate(monkeypatch, capsys, tmp_path, URL)
    assert Path(result['work_dir']) == legacy
    assert (legacy / 'actions.json').is_file()


def test_http_is_rejected_before_credentials_can_be_used(monkeypatch, capsys, tmp_path):
    def cannot_authenticate(*args, **kwargs):
        raise AssertionError('authentication attempted over HTTP')
    monkeypatch.setattr(nlm_course_polish, 'StudioClient', cannot_authenticate)
    monkeypatch.setattr(sys, 'argv', ['nlm_course_polish', 'run', URL.replace('https:', 'http:'), '--work-root', str(tmp_path)])
    assert nlm_course_polish.main() == 1
    assert json.loads(capsys.readouterr().out)['error'] == 'invalid_course'


def test_empty_or_incomplete_teaching_content_stops_before_writes(tmp_path):
    class MissingLecture(FakeMCP):
        def get_runtime_course_content(self, tenant, course_id):
            data = super().get_runtime_course_content(tenant, course_id)
            data['chapters'][0]['sections'][0]['verticals'][0]['blocks'] = [
                {'name': '本节要点', 'text': 'only the summary'}
            ]
            return data
    studio = FakeStudio()
    result = run_course(URL, mcp=MissingLecture(), studio=studio, analyze=analysis_plan, work_root=tmp_path)
    assert result['status'] == 'failed'
    assert result['error'] == 'source_mismatch'
    assert not studio.created


def test_duplicate_runtime_text_cannot_stand_in_for_missing_lecture(tmp_path):
    class DuplicateSummary(FakeMCP):
        def get_runtime_course_content(self, tenant, course_id):
            data = super().get_runtime_course_content(tenant, course_id)
            data['chapters'][0]['sections'][0]['verticals'][0]['blocks'] = [
                {'name': 'lecture', 'text': 'Review evidence.'},
                {'name': 'summary', 'text': 'Review evidence.'},
            ]
            return data

    studio = FakeStudio()
    result = run_course(URL, mcp=DuplicateSummary(), studio=studio, analyze=analysis_plan, work_root=tmp_path)
    assert result['status'] == 'failed'
    assert result['error'] == 'source_mismatch'
    assert not studio.created
    assert not studio.published


def test_single_question_read_error_enters_question_decision_branch(tmp_path):
    class UnreadableQuestion(FakeStudio):
        def get_block(self, locator):
            if locator == PROBLEM:
                raise WorkflowError('studio_error', 'Studio 返回 HTTP 404。')
            return super().get_block(locator)
    studio = UnreadableQuestion()
    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=analysis_plan, work_root=tmp_path)
    assert result['status'] == 'needs_question_decision'
    assert result['incomplete'] == [PROBLEM]
    assert result['incomplete_reasons'][PROBLEM]['error'] == 'studio_error'
    assert '404' in result['incomplete_reasons'][PROBLEM]['reason']
    assert not studio.created


def test_existing_unit_is_sorted_and_published_without_new_interaction(tmp_path):
    from tests.test_workflow import LESSON, SUMMARY, DISCUSSION
    studio = FakeStudio()
    def no_new_interaction(analysis):
        plan = analysis_plan(analysis)
        plan['interactions'] = []
        return plan
    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=no_new_interaction, work_root=tmp_path)
    assert [n['id'] for n in studio.find(UNIT)['child_info']['children']] == [LESSON, DISCUSSION, SUMMARY]
    assert studio.published[UNIT]['published'] is True
    assert not studio.created
    assert result['summaries'][0]['status'] == 'complete'


def test_course_workspace_is_distinct_for_case_sensitive_course_keys(monkeypatch, capsys, tmp_path):
    upper = locate(monkeypatch, capsys, tmp_path, 'https://studio.uat.firacademy.com/course/course-v1:ORG+COURSE+RUN')
    lower = locate(monkeypatch, capsys, tmp_path, 'https://studio.uat.firacademy.com/course/course-v1:org+COURSE+RUN')
    assert Path(upper['work_dir']).resolve() != Path(lower['work_dir']).resolve()


def test_previous_interaction_plan_resumes_after_question_settings_are_added(monkeypatch, tmp_path):
    import scripts.course_polish as workflow
    original = workflow._question_records
    def legacy_records(block, locator, parent):
        questions = original(block, locator, parent)
        for question in questions:
            question.pop('source_settings', None)
        return questions
    studio = FakeStudio()
    saved = None
    def first_plan(analysis):
        nonlocal saved
        saved = analysis_plan(analysis)
        return saved
    with monkeypatch.context() as patch:
        patch.setattr(workflow, '_question_records', legacy_records)
        first = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=first_plan, work_root=tmp_path)
    second = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=lambda analysis: saved, work_root=tmp_path)
    assert first['components'][0]['status'] == second['components'][0]['status'] == 'complete'
    assert len(studio.created) == 1


@pytest.mark.parametrize('invalid_child_info', [None, {}, {'children': None}, {'children': 'invalid'}, {'children': [None]}])
def test_concise_outline_rejects_explicit_malformed_children(tmp_path, invalid_child_info):
    class IncompleteOutline(FakeStudio):
        def get_course_structure(self, course_id):
            tree = super().get_course_structure(course_id)
            unit = tree['child_info']['children'][0]['child_info']['children'][0]['child_info']['children'][0]
            unit['child_info'] = invalid_child_info
            unit['has_children'] = True
            return tree
    studio = IncompleteOutline()
    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=analysis_plan, work_root=tmp_path)
    assert result['status'] == 'failed'
    assert result['error'] == 'structure_incomplete'
    assert not studio.created


class UnknownTrainingChildrenStudio(FakeStudio):
    def __init__(self):
        super().__init__()
        self.delete_calls = []

    def get_course_structure(self, course_id):
        tree = super().get_course_structure(course_id)

        def hide_training_children(item):
            if item['id'] == TRAINING:
                item.pop('child_info', None)
                item['has_children'] = True
                return
            for child in item.get('child_info', {}).get('children', []):
                hide_training_children(child)

        hide_training_children(tree)
        return tree

    def delete_vertical(self, locator):
        self.delete_calls.append(locator)


def test_missing_training_child_list_requires_decision_and_continue_preserves_unit(tmp_path):
    studio = UnknownTrainingChildrenStudio()
    analyzed = []

    def analyze(source):
        analyzed.append(source)
        return analysis_plan(source)

    pending = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=analyze, work_root=tmp_path)

    assert pending['status'] == 'needs_question_decision'
    assert pending['incomplete'] == [TRAINING]
    assert pending['incomplete_reasons'][TRAINING]['error'] == 'original_unit_structure_incomplete'
    assert not analyzed and not studio.created and not studio.published and not studio.delete_calls
    assert studio.find(TRAINING) is not None

    continued = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=analyze,
                           decide=lambda context: 'continue', work_root=tmp_path)

    assert continued['exam']['skipped'] is True
    assert studio.find(TRAINING) is not None
    assert not studio.delete_calls


def test_delete_refuses_unknown_live_training_children_even_when_snapshot_is_empty(tmp_path):
    from scripts.exam import _delete_units

    studio = UnknownTrainingChildrenStudio()
    snapshot = {
        'studio': {
            TRAINING: {'id': TRAINING, 'parent': SECTION, 'category': 'vertical',
                       'name': '在线训战', 'children': []},
        },
        'training': [{'id': TRAINING, 'parent': SECTION, 'children': []}],
        'questions': [],
    }

    deleted = _delete_units(course_identity(URL), studio, tmp_path, {}, snapshot)

    assert deleted == [{'vertical': TRAINING, 'status': 'unconfirmed', 'reason': '原单元的子组件列表未返回'}]
    assert not studio.delete_calls
    assert studio.find(TRAINING) is not None


def test_deleted_legacy_snapshot_with_unknown_children_requires_question_decision(tmp_path):
    identity = course_identity(URL)
    studio = UnknownTrainingChildrenStudio()
    original_index = _index_tree(studio.get_course_structure(COURSE), COURSE)
    for node in original_index.values():
        node.pop('children_known', None)
    original_training = original_index[TRAINING]
    snapshot = {
        'version': 1,
        'identity': identity,
        'studio': original_index,
        'runtime': FakeMCP().get_runtime_course_content('uat', COURSE),
        'questions': [],
        'training': [{'id': TRAINING, 'parent': original_training['parent'],
                      'children': original_training['children']}],
        'incomplete': [],
        'source_fingerprint': 'legacy-empty-question-snapshot',
        'grading': None,
        'selected': [],
        'excluded': [],
    }
    actions = {
        'snapshot_digest': _digest(snapshot),
        'nodes': {},
        'deletions': {TRAINING: {'status': 'deleted', 'parent': original_training['parent'],
                                 'children': original_training['children']}},
    }
    section = studio.find(SECTION)
    section['child_info']['children'] = [child for child in section['child_info']['children']
                                        if child['id'] != TRAINING]
    work_dir = _course_dir(tmp_path, identity)
    work_dir.mkdir(parents=True)
    (work_dir / 'migration-snapshot.json').write_text(json.dumps(snapshot), encoding='utf-8')
    (work_dir / 'exam-actions.json').write_text(json.dumps(actions), encoding='utf-8')

    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=analysis_plan, work_root=tmp_path)

    assert result['status'] == 'needs_question_decision'
    assert result['no_questions'] is False
    assert result['incomplete'] == [TRAINING]
    assert result['incomplete_reasons'][TRAINING]['error'] == 'original_unit_structure_incomplete'
    assert not studio.created and not studio.published and not studio.delete_calls
