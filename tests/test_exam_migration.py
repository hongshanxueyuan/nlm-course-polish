import copy
import json

import pytest

from scripts.course_polish import run_course
from tests.test_coursewide import CoursewideStudio
from tests.test_workflow import (
    COURSE, ROOT, TRAINING, PROBLEM, QUESTION_XML, URL,
    FakeMCP, analysis_plan, loc, node,
)

SUMMARY_CHAPTER = loc('chapter', 'summary-chapter')


class ExamStudio(CoursewideStudio):
    def __init__(self):
        super().__init__()
        self.find(ROOT)['child_info']['children'].append(node(SUMMARY_CHAPTER, '训战总结、训战输出', []))
        self.grading = {'graders': [{'type': '通关考试', 'weight': 0}, {'type': '训战作业', 'weight': 100}]}
        self.exam_created = []
        self.grader_types = {}
        self.deleted = []

    def get_grading_settings(self, course_id):
        assert course_id == COURSE
        return copy.deepcopy(self.grading)

    def create_exam_block(self, parent, category, display_name):
        locator = loc(category, f'exam{len(self.exam_created) + 1}')
        self.find(parent)['child_info']['children'].append(node(locator, display_name, [] if category in ('sequential', 'vertical') else None))
        self.blocks[locator] = {'id': locator, 'metadata': {}}
        self.exam_created.append(locator)
        return locator

    def set_grader_type(self, locator, grader):
        self.grader_types[locator] = grader

    def get_grader_type(self, locator):
        return self.grader_types.get(locator)

    def save_exam_problem(self, parent, locator, xml, markdown):
        self.blocks[locator] = {'id': locator, 'data': xml, 'metadata': {'markdown': markdown}}

    def delete_vertical(self, locator):
        def remove(parent):
            children = parent.get('child_info', {}).get('children', [])
            for child in list(children):
                if child['id'] == locator:
                    children.remove(child)
                    return True
                if remove(child):
                    return True
            return False
        assert remove(self.tree)
        self.deleted.append(locator)

    def publish_sequential(self, locator):
        self.published[locator] = {'published': True, 'has_changes': False}

    def get_course_publication_structure(self, course_id):
        tree = super().get_course_publication_structure(course_id)
        def add_state(item):
            if item['category'] == 'sequential':
                item.update(self.published.get(item['id'], {'published': False, 'has_changes': True}))
            for child in item.get('child_info', {}).get('children', []):
                add_state(child)
        add_state(tree)
        return tree


def test_course_migrates_original_question_with_one_point_and_preserves_grading(tmp_path):
    studio = ExamStudio()
    before_grading = copy.deepcopy(studio.grading)
    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=analysis_plan, work_root=tmp_path)

    assert result['status'] == 'complete'
    section, unit, problem = studio.exam_created
    assert studio.find(SUMMARY_CHAPTER)['child_info']['children'][0]['id'] == section
    assert studio.find(section)['child_info']['children'][0]['id'] == unit
    assert studio.find(unit)['child_info']['children'][0]['id'] == problem
    assert studio.get_grader_type(section) == '通关考试'
    assert studio.blocks[problem]['data'] == QUESTION_XML
    assert studio.blocks[problem]['metadata']['markdown'] == 'current question'
    assert studio.find(TRAINING) is None
    assert studio.grading == before_grading
    assert studio.published[unit]['published'] is True
    assert result['exam']['score'] == 1
    assert result['exam']['question_count'] == 1
    assert list(tmp_path.rglob('source-questions.json'))


def test_publication_without_vertical_child_details_uses_learner_render(tmp_path):
    class PublicationOutlineStudio(ExamStudio):
        def get_course_publication_structure(self, course_id):
            tree = super().get_course_publication_structure(course_id)
            def trim(item):
                if item['category'] == 'vertical':
                    item['has_children'] = bool(item.pop('child_info', {}).get('children'))
                    return
                for child in item.get('child_info', {}).get('children', []):
                    trim(child)
            trim(tree)
            return tree
    studio = PublicationOutlineStudio()
    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=analysis_plan, work_root=tmp_path)
    assert result['status'] == 'complete'
    assert all(item['status'] == 'complete' for item in result['publications'])


def test_completed_exam_and_interaction_resume_without_duplicates(tmp_path):
    class CountPublishCalls(ExamStudio):
        def __init__(self):
            super().__init__()
            self.publish_calls = []

        def publish_vertical(self, locator):
            self.publish_calls.append(locator)
            super().publish_vertical(locator)

        def publish_sequential(self, locator):
            self.publish_calls.append(locator)
            super().publish_sequential(locator)

    studio = CountPublishCalls()
    first = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=analysis_plan, work_root=tmp_path)
    first_publish_calls = list(studio.publish_calls)
    second = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=analysis_plan, work_root=tmp_path)
    assert first['status'] == second['status'] == 'complete'
    assert len(studio.exam_created) == 3
    assert len(studio.created) == 1
    assert studio.deleted == [TRAINING]
    assert second['exam']['question_count'] == second['exam']['score'] == 1
    assert studio.publish_calls == first_publish_calls
    assert all(item['attempts'] == 0 for item in second['publications'] if item.get('kind') != 'exam')
    exam_publication = next(item for item in second['publications'] if item.get('kind') == 'exam')
    assert all(attempts == 0 for attempts in exam_publication['attempts'].values())


def test_exam_publication_retries_only_confirmed_failed_section(tmp_path):
    class SectionPublishFailsOnce(ExamStudio):
        def __init__(self):
            super().__init__()
            self.exam_section_calls = 0

        def publish_sequential(self, locator):
            if locator in self.exam_created and locator.split('+type@')[1].split('+')[0] == 'sequential':
                self.exam_section_calls += 1
                if self.exam_section_calls == 1:
                    return
            super().publish_sequential(locator)

    studio = SectionPublishFailsOnce()
    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=analysis_plan, work_root=tmp_path)

    exam_publication = next(item for item in result['publications'] if item.get('kind') == 'exam')
    assert exam_publication['status'] == 'complete'
    assert exam_publication['attempts'][exam_publication['vertical']] == 1
    assert exam_publication['attempts'][exam_publication['section']] == 2
    assert studio.exam_section_calls == 2


def test_exam_section_retries_when_published_child_list_omits_exam_unit(tmp_path):
    class SectionChildrenOmittedOnce(ExamStudio):
        def __init__(self):
            super().__init__()
            self.exam_section_calls = 0
            self.omit_exam_unit = False

        def publish_sequential(self, locator):
            if locator in self.exam_created and '+type@sequential+' in locator:
                self.exam_section_calls += 1
            super().publish_sequential(locator)
            if locator in self.exam_created and '+type@sequential+' in locator:
                self.omit_exam_unit = self.exam_section_calls == 1

        def get_course_publication_structure(self, course_id):
            tree = super().get_course_publication_structure(course_id)
            if self.omit_exam_unit:
                def omit_unit(item):
                    if item['id'] in self.exam_created and '+type@sequential+' in item['id']:
                        item['child_info']['children'] = []
                        return
                    for child in item.get('child_info', {}).get('children', []):
                        omit_unit(child)
                omit_unit(tree)
            return tree

    studio = SectionChildrenOmittedOnce()
    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=analysis_plan, work_root=tmp_path)

    exam_publication = next(item for item in result['publications'] if item.get('kind') == 'exam')
    assert exam_publication['status'] == 'complete'
    assert exam_publication['attempts'][exam_publication['vertical']] == 2
    assert exam_publication['attempts'][exam_publication['section']] == 2
    assert studio.exam_section_calls == 2


@pytest.mark.parametrize('interrupted_category', ['sequential', 'vertical'])
def test_resumes_recorded_empty_exam_container_from_concise_outline(tmp_path, interrupted_category):
    from scripts.course_polish import WorkflowError

    class ConciseEmptyStudio(ExamStudio):
        def __init__(self):
            super().__init__()
            self.interrupted = False
            self.fail_next_read = False

        def create_exam_block(self, parent, category, display_name):
            locator = super().create_exam_block(parent, category, display_name)
            if category == interrupted_category and not self.interrupted:
                self.interrupted = True
                self.fail_next_read = True
            return locator

        def get_course_structure(self, course_id):
            if self.fail_next_read:
                self.fail_next_read = False
                raise WorkflowError('network', '创建后暂时无法读取大纲。')
            tree = super().get_course_structure(course_id)

            def omit_empty_child_info(item):
                info = item.get('child_info')
                if item['category'] in {'sequential', 'vertical'} and isinstance(info, dict) and info.get('children') == []:
                    item.pop('child_info')
                    item['has_children'] = True
                    return
                for child in info.get('children', []) if isinstance(info, dict) else []:
                    omit_empty_child_info(child)

            omit_empty_child_info(tree)
            return tree

    studio = ConciseEmptyStudio()
    first = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=analysis_plan, work_root=tmp_path)
    expected_created = 1 if interrupted_category == 'sequential' else 2
    assert first['status'] == 'partial'
    assert len(studio.exam_created) == expected_created
    checkpoint = json.loads(next(tmp_path.rglob('exam-actions.json')).read_text(encoding='utf-8'))
    key = 'section' if interrupted_category == 'sequential' else 'vertical'
    recorded = checkpoint['nodes'][key]['locator']
    assert recorded == studio.exam_created[-1]
    assert studio.find(TRAINING) is not None

    second = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=analysis_plan, work_root=tmp_path)
    assert second['status'] == 'complete'
    assert len(studio.exam_created) == 3
    assert recorded == studio.exam_created[expected_created - 1]
    assert len(studio.created) == 1
    assert studio.deleted == [TRAINING]
    assert second['exam']['score'] == 1


def test_changed_original_question_is_preserved_before_deletion(tmp_path):
    class ChangesOriginal(ExamStudio):
        def save_exam_problem(self, parent, locator, xml, markdown):
            super().save_exam_problem(parent, locator, xml, markdown)
            self.blocks[PROBLEM]['data'] = QUESTION_XML.replace('The customer need', 'Changed externally')
    studio = ChangesOriginal()
    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=analysis_plan, work_root=tmp_path)
    assert studio.find(TRAINING) is not None
    assert result['exam']['status'] in {'unconfirmed', 'partial'}
    assert result['exam']['deletions'][0]['status'] == 'unconfirmed'


def add_question(studio, suffix):
    locator = loc('problem', suffix)
    xml = QUESTION_XML.replace('What should be checked first?', f'Question {suffix}?')
    studio.find(TRAINING)['child_info']['children'].append(node(locator, suffix))
    studio.blocks[locator] = {'id': locator, 'data': xml, 'metadata': {'markdown': f'markdown {suffix}'}}
    return locator


def test_fewer_usable_questions_and_conflict_are_migrated_without_rewriting(tmp_path):
    studio = ExamStudio()
    add_question(studio, 'question2')
    conflict = add_question(studio, 'conflict')
    def choose(analysis):
        plan = analysis_plan(analysis)
        plan['exam'] = {
            'selected': [q['id'] for q in analysis['questions'] if q['source_locator'] != conflict],
            'excluded': [{'id': q['id'], 'kind': 'answer_conflict', 'reason': '答案与课程讲解疑似冲突'}
                         for q in analysis['questions'] if q['source_locator'] == conflict],
        }
        return plan
    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=choose, work_root=tmp_path)
    assert result['status'] == 'complete'
    assert result['exam']['question_count'] == 2
    assert result['exam']['score'] == 2
    assert result['exam']['excluded'][0]['kind'] == 'answer_conflict'
    assert len([x for x in studio.exam_created if '+type@problem+' in x]) == 2
    assert studio.find(TRAINING) is None


def test_zero_usable_questions_removes_original_after_snapshot_without_empty_exam(tmp_path):
    studio = ExamStudio()
    def exclude_all(analysis):
        plan = analysis_plan(analysis)
        plan['exam'] = {'selected': [], 'excluded': [
            {'id': q['id'], 'kind': 'answer_conflict', 'reason': '答案疑似冲突'} for q in analysis['questions']
        ]}
        return plan
    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=exclude_all, work_root=tmp_path)
    assert result['exam']['question_count'] == 0
    assert not studio.exam_created
    assert studio.find(TRAINING) is None
    assert list(tmp_path.rglob('migration-snapshot.json'))
    assert result['exam']['excluded'][0]['kind'] == 'answer_conflict'


def test_course_without_questions_requires_choice_before_deleting(tmp_path):
    studio = ExamStudio()
    studio.find(TRAINING)['child_info']['children'] = []
    pending = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=analysis_plan, work_root=tmp_path)
    assert pending['status'] == 'needs_question_decision'
    assert pending['no_questions'] is True
    assert studio.find(TRAINING) is not None
    continued = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=analysis_plan, work_root=tmp_path,
                           decide=lambda context: 'continue')
    assert not studio.exam_created
    assert studio.find(TRAINING) is None
    assert continued['exam']['question_count'] == 0
    assert continued['exam']['preserved_units'] == []
    assert list(tmp_path.rglob('migration-snapshot.json'))


def test_course_without_questions_deletes_original_when_grading_is_unavailable(tmp_path):
    from scripts.course_polish import WorkflowError

    class NoGradingRead(ExamStudio):
        def get_grading_settings(self, course_id):
            raise WorkflowError('permission', '评分配置不可读取。')

    studio = NoGradingRead()
    studio.find(TRAINING)['child_info']['children'] = []
    pending = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=analysis_plan, work_root=tmp_path)
    assert pending['status'] == 'needs_question_decision'

    continued = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=analysis_plan, work_root=tmp_path,
                           decide=lambda context: 'continue')
    resumed = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=analysis_plan, work_root=tmp_path)

    assert continued['exam']['status'] == resumed['exam']['status'] == 'complete'
    assert continued['exam']['grading_status'] == resumed['exam']['grading_status'] == 'not_required'
    assert 'grading_before' not in continued['exam'] and 'grading_after' not in continued['exam']
    assert 'grading_before' not in resumed['exam'] and 'grading_after' not in resumed['exam']
    assert not studio.exam_created
    assert studio.find(TRAINING) is None
    snapshot = json.loads(next(tmp_path.rglob('migration-snapshot.json')).read_text(encoding='utf-8'))
    assert snapshot['grading'] is None


def test_incomplete_questions_continue_preserves_original_and_skips_exam(tmp_path):
    studio = ExamStudio()
    studio.blocks[PROBLEM]['data'] = ''
    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=analysis_plan, work_root=tmp_path,
                        decide=lambda context: 'continue')
    assert studio.find(TRAINING) is not None
    assert not studio.exam_created
    assert result['exam']['status'] == 'skipped'
    assert result['components'][0]['status'] == 'complete'


def test_missing_summary_or_grader_preserves_original_while_interaction_is_published(tmp_path):
    for case in ('summary', 'grading'):
        studio = ExamStudio()
        if case == 'summary':
            studio.find(ROOT)['child_info']['children'][-1]['display_name'] = '其他章节'
        else:
            studio.grading['graders'] = [{'type': '训战作业', 'weight': 100}]
        result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=analysis_plan, work_root=tmp_path / case)
        assert result['status'] == 'partial'
        assert result['exam']['status'] == 'skipped'
        assert studio.find(TRAINING) is not None
        assert not studio.exam_created
        assert studio.published[loc('vertical', 'teaching')]['published'] is True


def test_save_timeout_with_matching_readback_confirms_exam_and_deletes_original(tmp_path):
    class TimeoutAfterSave(ExamStudio):
        def save_exam_problem(self, parent, locator, xml, markdown):
            super().save_exam_problem(parent, locator, xml, markdown)
            raise TimeoutError('response lost')
    studio = TimeoutAfterSave()
    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=analysis_plan, work_root=tmp_path)
    assert result['exam']['status'] == 'complete'
    assert result['exam']['score'] == 1
    assert studio.find(TRAINING) is None


def test_create_timeout_is_not_blindly_repeated(tmp_path):
    class TimeoutAfterCreate(ExamStudio):
        def create_exam_block(self, parent, category, display_name):
            locator = super().create_exam_block(parent, category, display_name)
            if category == 'sequential':
                raise TimeoutError('response lost')
            return locator
    studio = TimeoutAfterCreate()
    first = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=analysis_plan, work_root=tmp_path)
    second = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=analysis_plan, work_root=tmp_path)
    assert first['exam']['status'] == second['exam']['status'] == 'unconfirmed'
    assert len(studio.exam_created) == 1
    assert studio.find(TRAINING) is not None


def test_exam_score_is_one_even_when_original_input_has_explicit_points(tmp_path):
    studio = ExamStudio()
    studio.blocks[PROBLEM]['data'] = QUESTION_XML.replace('type="MultipleChoice"', 'type="MultipleChoice" points="3"')
    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=analysis_plan, work_root=tmp_path)
    problem = [x for x in studio.exam_created if '+type@problem+' in x][0]
    assert 'points="1"' in studio.blocks[problem]['data']
    assert 'The customer need' in studio.blocks[problem]['data']
    assert result['exam']['score'] == result['exam']['question_count'] == 1
    assert studio.find(TRAINING) is None


def test_saved_exam_with_wrong_problem_weight_preserves_original(tmp_path):
    class WrongWeight(ExamStudio):
        def save_exam_problem(self, parent, locator, xml, markdown):
            super().save_exam_problem(parent, locator, xml, markdown)
            self.blocks[locator]['metadata']['weight'] = 2
    studio = WrongWeight()
    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=analysis_plan, work_root=tmp_path)
    assert result['exam']['status'] in {'failed', 'unconfirmed'}
    assert studio.find(TRAINING) is not None


TRAINING_2 = loc('vertical', 'training2')
PROBLEM_2 = loc('problem', 'problem2')


class TwoTrainingStudio(ExamStudio):
    def __init__(self):
        super().__init__()
        self.find(loc('sequential', 'section'))['child_info']['children'].append(
            node(TRAINING_2, '在线训战', [node(PROBLEM_2, '原题二')]))
        self.blocks[PROBLEM_2] = {'id': PROBLEM_2,
                                  'data': QUESTION_XML.replace('What should be checked first?', 'Second question?'),
                                  'metadata': {'markdown': 'second question'}}


def select_all(analysis):
    plan = analysis_plan(analysis)
    plan['exam'] = {'selected': [q['id'] for q in analysis['questions']], 'excluded': []}
    return plan


def test_failed_deletion_is_retried_after_other_work(tmp_path):
    from scripts.course_polish import WorkflowError
    class FailsOnce(TwoTrainingStudio):
        def __init__(self):
            super().__init__()
            self.failed = False
        def delete_vertical(self, locator):
            if locator == TRAINING_2 and not self.failed:
                self.failed = True
                raise WorkflowError('permission', 'temporarily refused')
            return super().delete_vertical(locator)
    studio = FailsOnce()
    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=select_all, work_root=tmp_path)
    assert result['exam']['status'] == 'complete'
    assert studio.find(TRAINING) is None and studio.find(TRAINING_2) is None
    assert result['exam']['score'] == 2


def test_partial_deletion_recovers_original_question_pool_without_repeating_uncertain_delete(tmp_path):
    class UncertainSecond(TwoTrainingStudio):
        def delete_vertical(self, locator):
            if locator == TRAINING_2:
                raise TimeoutError('delete uncertain')
            return super().delete_vertical(locator)
    studio = UncertainSecond()
    first = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=select_all, work_root=tmp_path)
    snapshot_file = next(tmp_path.rglob('source-questions.json'))
    original_snapshot = snapshot_file.read_text(encoding='utf-8')
    second = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=select_all, work_root=tmp_path)
    assert first['exam']['status'] == second['exam']['status'] == 'partial'
    assert studio.find(TRAINING) is None and studio.find(TRAINING_2) is not None
    assert first['exam']['preserved_units'] == second['exam']['preserved_units'] == []
    assert first['exam']['unconfirmed_units'] == second['exam']['unconfirmed_units'] == [TRAINING_2]
    assert len(studio.exam_created) == 4
    assert len(studio.created) == 1
    assert second['exam']['question_count'] == 2
    assert snapshot_file.read_text(encoding='utf-8') == original_snapshot


def test_course_entry_uses_real_exam_http_protocol_shapes(tmp_path):
    from urllib.parse import unquote, urlsplit
    from scripts.course_polish import course_identity
    from scripts.studio import StudioClient
    from tests.test_studio_protocol import Response, StudioTransport

    course = ExamStudio()
    class ExamTransport(StudioTransport):
        def request(self, method, url, **kwargs):
            path = unquote(urlsplit(url).path)
            if path == f'/settings/grading/{COURSE}' and method == 'GET':
                return Response(course.get_grading_settings(COURSE))
            if path == '/xblock/' and method == 'POST':
                body = kwargs['json']
                if body['category'] in {'sequential', 'vertical', 'problem'}:
                    if body['category'] == 'problem':
                        assert body['boilerplate'] == 'multiplechoice.yaml'
                    locator = course.create_exam_block(body['parent_locator'], body['category'], body['display_name'])
                    return Response({'locator': locator})
            if path.startswith('/xblock/'):
                locator = path.removeprefix('/xblock/')
                if method == 'GET' and kwargs.get('params') == {'fields': 'graderType'}:
                    return Response({'graderType': course.get_grader_type(locator) or 'notgraded', 'location': locator})
                if method == 'POST' and 'graderType' in kwargs.get('json', {}):
                    course.set_grader_type(locator, kwargs['json']['graderType'])
                    return Response({'graderType': kwargs['json']['graderType']})
                if method == 'POST' and kwargs.get('headers', {}).get('X-HTTP-Method-Override') == 'PUT' and '+type@problem+' in locator:
                    body = kwargs['json']
                    course.save_exam_problem(loc('vertical', 'exam2'), locator, body['data'], body['metadata']['markdown'])
                    return Response({'id': locator})
                if method == 'DELETE':
                    course.delete_vertical(locator)
                    return Response({})
                if method == 'POST' and kwargs.get('headers', {}).get('X-HTTP-Method-Override') == 'PATCH' and '+type@sequential+' in locator:
                    course.publish_sequential(locator)
                    return Response({'id': locator})
            return super().request(method, url, **kwargs)
    transport = ExamTransport(course)
    studio = StudioClient(course_identity(URL), environ={'FIRA_SAAS_OP_COOKIE': 'sessionid=test; csrftoken=csrf'},
                          session_factory=lambda: transport)
    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=analysis_plan, work_root=tmp_path)
    assert result['status'] == 'complete'
    assert result['exam']['score'] == 1
    assert course.find(TRAINING) is None
    assert course.grader_types[course.exam_created[0]] == '通关考试'
    assert course.blocks[course.exam_created[-1]]['data'] == QUESTION_XML


def test_exam_publish_timeout_is_reconciled_from_publication_state(tmp_path):
    class LostPublishResponse(ExamStudio):
        def publish_vertical(self, locator):
            super().publish_vertical(locator)
            raise TimeoutError('published but response lost')
    studio = LostPublishResponse()
    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=analysis_plan, work_root=tmp_path)
    assert result['status'] == 'complete'
    assert all(item['status'] == 'complete' for item in result['publications'])
    assert studio.published[result['exam']['section']]['published']


def test_final_grading_readback_detects_change_after_publication(tmp_path):
    class GradingChangesOnPublish(ExamStudio):
        def publish_sequential(self, locator):
            super().publish_sequential(locator)
            self.grading['graders'][0]['weight'] = 10
    studio = GradingChangesOnPublish()
    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=analysis_plan, work_root=tmp_path)
    assert result['status'] == 'partial'
    assert result['exam']['status'] == 'unconfirmed'
    assert result['exam']['grading_before'] != result['exam']['grading_after']


def test_exam_grading_permission_failure_reports_actual_reason_and_keeps_original(tmp_path):
    from scripts.course_polish import WorkflowError
    class BadGrading(ExamStudio):
        def get_grading_settings(self, course_id):
            raise WorkflowError('permission', '评分配置权限不足。')
    studio = BadGrading()
    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=analysis_plan, work_root=tmp_path)
    assert result['exam']['error'] == 'permission'
    assert '权限不足' in result['exam']['reason']
    assert studio.find(TRAINING) is not None
    assert studio.published[loc('vertical', 'teaching')]['published']


def test_final_original_unit_read_failure_reports_its_actual_cause(tmp_path):
    from scripts.course_polish import WorkflowError

    class FinalReadForbidden(ExamStudio):
        def __init__(self):
            super().__init__()
            self.grading_reads = 0

        def get_grading_settings(self, course_id):
            self.grading_reads += 1
            return super().get_grading_settings(course_id)

        def get_course_structure(self, course_id):
            if self.grading_reads >= 3:
                raise WorkflowError('permission', '最终课程结构权限不足。')
            return super().get_course_structure(course_id)

    studio = FinalReadForbidden()
    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=analysis_plan, work_root=tmp_path)
    assert result['status'] == 'partial'
    assert result['exam']['unconfirmed_units'] == [TRAINING]
    assert result['exam']['error'] == 'permission'
    assert '权限不足' in result['exam']['reason']


def test_final_structure_read_failure_is_unconfirmed_even_without_original_units(tmp_path):
    from scripts.course_polish import WorkflowError

    class NoTrainingMCP(FakeMCP):
        def get_runtime_course_content(self, tenant, course_id):
            data = super().get_runtime_course_content(tenant, course_id)
            verticals = data['chapters'][0]['sections'][0]['verticals']
            data['chapters'][0]['sections'][0]['verticals'] = [v for v in verticals if v['block_location'] != TRAINING]
            return data

    class FinalReadForbidden(ExamStudio):
        def __init__(self):
            super().__init__()
            self.fail_final_structure_read = False
            self.delete_vertical(TRAINING)

        def get_course_publication_structure(self, course_id):
            result = super().get_course_publication_structure(course_id)
            self.fail_final_structure_read = True
            return result

        def get_course_structure(self, course_id):
            if self.fail_final_structure_read:
                raise WorkflowError('permission', '最终课程结构权限不足。')
            return super().get_course_structure(course_id)

    studio = FinalReadForbidden()
    result = run_course(URL, mcp=NoTrainingMCP(), studio=studio, analyze=analysis_plan, work_root=tmp_path,
                        decide=lambda context: 'continue')
    assert result['status'] == 'partial'
    assert result['exam']['status'] == 'unconfirmed'
    assert result['exam']['error'] == 'permission'


def test_uncertain_exam_save_never_overwrites_later_changes_on_resume(tmp_path):
    class InterruptedSave(ExamStudio):
        def __init__(self):
            super().__init__()
            self.save_calls = 0
        def save_exam_problem(self, parent, locator, xml, markdown):
            self.save_calls += 1
            super().save_exam_problem(parent, locator, xml, markdown)
            self.blocks[locator]['data'] = QUESTION_XML.replace('The customer need', 'External edit')
            raise TimeoutError('response lost')
    studio = InterruptedSave()
    first = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=analysis_plan, work_root=tmp_path)
    second = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=analysis_plan, work_root=tmp_path)
    assert first['exam']['status'] == second['exam']['status'] == 'unconfirmed'
    assert studio.save_calls == 1
    assert studio.find(TRAINING) is not None


def test_changed_exam_grader_is_not_overwritten_on_resume(tmp_path):
    studio = ExamStudio()
    first = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=analysis_plan, work_root=tmp_path)
    section = first['exam']['section']
    studio.grader_types[section] = '训战作业'
    second = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=analysis_plan, work_root=tmp_path)
    assert second['exam']['status'] == 'unconfirmed'
    assert studio.grader_types[section] == '训战作业'


def test_live_runtime_training_missing_from_studio_requires_choice_without_duplicate_exam(tmp_path):
    studio = ExamStudio()
    studio.delete_vertical(TRAINING)
    existing = studio.create_exam_block(SUMMARY_CHAPTER, 'sequential', '通关考试')
    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=analysis_plan, work_root=tmp_path)
    assert result['status'] == 'needs_question_decision'
    assert TRAINING in result['incomplete']
    assert result['incomplete_reasons'][TRAINING]['error'] == 'original_unit_unconfirmed'
    assert studio.exam_created == [existing]
    assert not studio.created


def test_missing_original_unit_remains_unconfirmed_when_user_continues(tmp_path):
    studio = ExamStudio()
    studio.delete_vertical(TRAINING)
    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=analysis_plan, work_root=tmp_path,
                        decide=lambda context: 'continue')
    assert result['exam']['preserved_units'] == []
    assert result['exam']['unconfirmed_units'] == [TRAINING]
    assert result['status'] == 'partial'
    assert not studio.exam_created


def test_partial_deletion_with_changed_remaining_question_requires_new_choice(tmp_path):
    class UncertainSecond(TwoTrainingStudio):
        def delete_vertical(self, locator):
            if locator == TRAINING_2:
                raise TimeoutError('delete uncertain')
            return super().delete_vertical(locator)
    studio = UncertainSecond()
    first = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=select_all, work_root=tmp_path)
    original = next(tmp_path.rglob('source-questions.json')).read_text(encoding='utf-8')
    studio.blocks[PROBLEM_2]['data'] = studio.blocks[PROBLEM_2]['data'].replace('The customer need', 'Changed externally')
    second = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=select_all, work_root=tmp_path)
    assert first['exam']['status'] == 'partial'
    assert second['status'] == 'needs_question_decision'
    assert second['incomplete_reasons'][TRAINING_2]['error'] == 'original_changed'
    assert studio.find(TRAINING_2) is not None
    assert len(studio.exam_created) == 4
    assert next(tmp_path.rglob('source-questions.json')).read_text(encoding='utf-8') == original
    continued = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=select_all, work_root=tmp_path,
                           decide=lambda context: 'continue')
    assert continued['exam']['preserved_units'] == [TRAINING_2]
    assert continued['exam']['unconfirmed_units'] == []


def test_grader_timeout_is_confirmed_by_readback(tmp_path):
    class LostGraderResponse(ExamStudio):
        def set_grader_type(self, locator, grader):
            super().set_grader_type(locator, grader)
            raise TimeoutError('response lost')
    studio = LostGraderResponse()
    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=analysis_plan, work_root=tmp_path)
    assert result['exam']['status'] == 'complete'
    assert studio.find(TRAINING) is None


def test_source_question_scoring_settings_are_snapshotted_without_copying_weight(tmp_path):
    import json
    studio = ExamStudio()
    studio.blocks[PROBLEM]['metadata'].update({'weight': 3, 'max_attempts': 2})
    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=analysis_plan, work_root=tmp_path)
    snap = json.loads(next(tmp_path.rglob('source-questions.json')).read_text(encoding='utf-8'))
    assert snap['questions'][0]['source_settings']['weight'] == 3
    assert snap['questions'][0]['source_settings']['max_attempts'] == 2
    exam_problem = [x for x in studio.exam_created if '+type@problem+' in x][0]
    assert studio.blocks[exam_problem]['metadata'].get('weight') is None
    assert studio.blocks[exam_problem]['metadata'].get('max_attempts') is None
    assert result['exam']['score'] == 1


def test_exam_creation_permission_failure_reports_cause_and_continues_interactions(tmp_path):
    from scripts.course_polish import WorkflowError
    class DeniedExam(ExamStudio):
        def create_exam_block(self, parent, category, display_name):
            raise WorkflowError('permission', '考试结构权限不足。')
    studio = DeniedExam()
    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=analysis_plan, work_root=tmp_path)
    assert result['exam']['error'] == 'permission'
    assert '权限不足' in result['exam']['reason']
    assert studio.find(TRAINING) is not None
    assert studio.published[loc('vertical', 'teaching')]['published']
