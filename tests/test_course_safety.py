import json
import sys
from pathlib import Path

import pytest

from scripts import nlm_course_polish
from scripts.course_polish import _gallery_caption_fingerprint, run_course
from tests.test_workflow import CHAPTER, COURSE, SECTION, TRAINING, FakeMCP, FakeStudio, UNIT, URL, analysis_plan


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


def test_validate_plan_is_offline_and_does_not_echo_course_content(monkeypatch, capsys, tmp_path):
    studio = FakeStudio()
    initial = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=None, work_root=tmp_path)
    assert initial['status'] == 'analysis_required'
    directory = Path(initial['work_dir'])
    snapshot = json.loads((directory / 'analysis-input.json').read_text(encoding='utf-8'))
    proposal = analysis_plan(snapshot)
    proposal['interactions'][0]['question'] = 'PRIVATE_COURSE_INTERACTION'
    proposal_path = directory / 'proposed-plan.json'
    proposal_path.write_text(json.dumps(proposal), encoding='utf-8')

    def no_remote_access(*args, **kwargs):
        raise AssertionError('validation must not access a remote service')

    monkeypatch.setattr(nlm_course_polish, 'StudioClient', no_remote_access)
    monkeypatch.setattr(nlm_course_polish, 'FileMCP', no_remote_access)
    monkeypatch.setattr(sys, 'argv', ['nlm_course_polish', 'validate', URL, '--work-root', str(tmp_path),
                                    '--plan', str(proposal_path)])
    assert nlm_course_polish.main() == 0
    output = capsys.readouterr().out
    assert json.loads(output)['status'] == 'valid'
    assert json.loads(output)['interaction_count'] == 1
    assert 'PRIVATE_COURSE_INTERACTION' not in output
    assert not (directory / 'plan.json').exists()
    assert not (directory / 'actions.json').exists()
    assert not studio.created and not studio.deleted and not studio.published

    proposal['source_fingerprint'] = 'stale'
    proposal_path.write_text(json.dumps(proposal), encoding='utf-8')
    assert nlm_course_polish.main() == 1
    invalid = json.loads(capsys.readouterr().out)
    assert invalid['status'] == 'failed' and invalid['error'] == 'invalid_plan'
    assert not studio.created and not studio.deleted and not studio.published


def test_run_plan_requires_a_locally_validated_aggregate_before_studio_access(monkeypatch, capsys, tmp_path):
    studio = FakeStudio()
    initial = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=None, work_root=tmp_path)
    directory = Path(initial["work_dir"])
    snapshot = json.loads((directory / "analysis-input.json").read_text(encoding="utf-8"))
    plan = analysis_plan(snapshot)
    plan["interactions"] = []
    plan.update({
        "artifact_owner": "course-polish-coordinator",
        "analysis_status": "partial",
        "caption_fingerprint": _gallery_caption_fingerprint(snapshot["runtime"]),
        "section_statuses": [{
            "chapter": CHAPTER,
            "section": SECTION,
            "status": "result_unavailable",
            "reason": "chapter_result_missing",
            "interaction_ids": [],
        }],
    })
    proposal_path = directory / "proposed-plan.json"
    proposal_path.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")

    def no_remote_access(*args, **kwargs):
        raise AssertionError("run --plan must validate the aggregate before connecting to Studio or MCP")

    monkeypatch.setattr(nlm_course_polish, "StudioClient", no_remote_access)
    monkeypatch.setattr(nlm_course_polish, "FileMCP", no_remote_access)
    monkeypatch.setattr(sys, "argv", ["nlm_course_polish", "run", URL, "--work-root", str(tmp_path),
                                      "--plan", str(proposal_path)])

    assert nlm_course_polish.main() == 1
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "failed" and result["error"] == "invalid_plan"
    assert not (directory / "actions.json").exists()
    assert not studio.created and not studio.deleted and not studio.published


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


def test_existing_component_order_is_preserved_when_no_interaction_is_planned(tmp_path):
    studio = FakeStudio()
    original_teaching = [item['id'] for item in studio.find(UNIT)['child_info']['children']]
    original_training = [item['id'] for item in studio.find(TRAINING)['child_info']['children']]

    def no_new_interaction(analysis):
        plan = analysis_plan(analysis)
        plan['interactions'] = []
        return plan

    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=no_new_interaction, work_root=tmp_path)
    assert result['status'] == 'partial'
    assert result['components'][0]['status'] == 'skipped'
    assert [item['id'] for item in studio.find(UNIT)['child_info']['children']] == original_teaching
    assert [item['id'] for item in studio.find(TRAINING)['child_info']['children']] == original_training
    assert not studio.created
    assert not studio.deleted
    assert not studio.published


def test_course_workspace_is_distinct_for_case_sensitive_course_keys(monkeypatch, capsys, tmp_path):
    upper = locate(monkeypatch, capsys, tmp_path, 'https://studio.uat.firacademy.com/course/course-v1:ORG+COURSE+RUN')
    lower = locate(monkeypatch, capsys, tmp_path, 'https://studio.uat.firacademy.com/course/course-v1:org+COURSE+RUN')
    assert Path(upper['work_dir']).resolve() != Path(lower['work_dir']).resolve()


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


def test_unknown_training_children_do_not_block_analysis_or_remove_unit(tmp_path):
    studio = UnknownTrainingChildrenStudio()
    analyzed = []

    def analyze(source):
        analyzed.append(source)
        return analysis_plan(source)

    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=analyze, work_root=tmp_path)

    assert result['status'] == 'partial'
    assert len(analyzed) == 1
    assert result['components'][0]['status'] == 'skipped'
    assert result['training_units']['preserved'] == []
    assert result['training_units']['unconfirmed'] == [TRAINING]
    assert studio.find(TRAINING) is not None
    assert not studio.created
    assert not studio.deleted
    assert not studio.published
