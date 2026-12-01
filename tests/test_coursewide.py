import copy
import html
import json
import sys
from urllib.parse import unquote, urlsplit

import pytest

from scripts.course_polish import WorkflowError, course_identity, run_course
from scripts.studio import StudioClient
from scripts import nlm_course_polish
from tests.test_studio_protocol import Response, StudioTransport
from tests.test_workflow import CHAPTER, COURSE, DISCUSSION, PROBLEM, SECTION, FakeMCP, FakeStudio, URL, UNIT, analysis_plan, loc, node


class CoursewideStudio(FakeStudio):
    def configure_survey(self, parent, locator, fields):
        self.blocks[locator]["metadata"] = copy.deepcopy(fields)
        self.find(locator)["display_name"] = fields["display_name"]

    def configure_discussion(self, parent, locator, fields):
        self.blocks[locator]["metadata"] = copy.deepcopy(fields["values"])
        self.find(locator)["display_name"] = fields["values"]["display_name"]

    def configure_word_cloud(self, parent, locator, fields):
        self.blocks[locator]["metadata"] = copy.deepcopy(fields)
        self.find(locator)["display_name"] = fields["display_name"]

    def configure_debate(self, parent, locator, fields):
        self.blocks[locator]["metadata"] = copy.deepcopy(fields)
        self.find(locator)["display_name"] = fields["display_name"]


SECTION_2 = loc("sequential", "section2")
UNIT_2 = loc("vertical", "teaching2")
LESSON_2 = loc("html", "lesson2")
SUMMARY_2 = loc("html", "summary2")


class TwoUnitsStudio(CoursewideStudio):
    def __init__(self):
        super().__init__()
        self.find(CHAPTER)["child_info"]["children"].append(node(SECTION_2, "Lesson 2", [
            node(UNIT_2, "赋能内容", [node(LESSON_2, "讲解"), node(SUMMARY_2, "本节要点")])
        ]))


class TwoUnitsMCP(FakeMCP):
    def get_runtime_course_content(self, tenant, course_id):
        result = super().get_runtime_course_content(tenant, course_id)
        result["chapters"][0]["sections"].append({"block_location": SECTION_2, "name": "Lesson 2", "verticals": [
            {"block_location": UNIT_2, "name": "赋能内容", "blocks": [{"name": "讲解", "text": "Collect evidence."}, {"name": "本节要点", "text": "Review evidence."}]}
        ]})
        return result


def two_units_plan(analysis):
    result = analysis_plan(analysis)
    result["course_analysis"]["sections"].append({"section": SECTION_2, "goal": "Collect evidence",
                                                    "importance": "普通", "basis": "The second lesson explains evidence."})
    result["interactions"].append({**result["interactions"][0], "id": "second-poll", "section": SECTION_2,
                                   "vertical": UNIT_2, "title": "第二节投票"})
    return result


def learner_vertical_html(locator, children):
    items = [f'<div class="xblock xblock-student_view-vertical" data-usage-id="{locator}" data-block-type="vertical">',
             '<div class="vert-mod">']
    items.extend(f'<div class="vert vert-{index}" data-id="{child}"></div>'
                 for index, child in enumerate(children))
    items.extend(["</div>", "</div>"])
    return "\n".join(items)


def publish_without_interactions(analysis):
    return {
        "source_fingerprint": analysis["source_fingerprint"],
        "course_analysis": {"facts": ["原题需要人工核对"], "inferences": [], "sections": [
            {"section": SECTION, "goal": "核对课程内容", "importance": "重点", "basis": "课程现有教学内容。"},
        ]},
        "interactions": [],
    }


class UnknownLiveChildrenStudio(FakeStudio):
    def __init__(self, *, publish_success_after=None, published_before=None):
        super().__init__()
        self.blocks[PROBLEM]["data"] = ""
        self.publish_success_after = publish_success_after
        self.publish_calls = 0
        self.hide_children_after_reorder = False
        if published_before:
            self.published[UNIT] = published_before

    def get_course_structure(self, course_id):
        tree = super().get_course_structure(course_id)
        if self.hide_children_after_reorder:
            def hide_target(item):
                if item["id"] == UNIT:
                    item.pop("child_info", None)
                    item["has_children"] = True
                    return
                for child in item.get("child_info", {}).get("children", []):
                    hide_target(child)

            hide_target(tree)
        return tree

    def reorder_children(self, parent, children):
        super().reorder_children(parent, children)
        if parent == UNIT:
            self.hide_children_after_reorder = True

    def publish_vertical(self, locator):
        if locator == UNIT:
            self.publish_calls += 1
            if self.publish_success_after is None or self.publish_calls < self.publish_success_after:
                return
        super().publish_vertical(locator)


def run_with_unknown_live_children(tmp_path, studio):
    return run_course(URL, mcp=FakeMCP(), studio=studio, analyze=publish_without_interactions,
                      decide=lambda _: "continue", work_root=tmp_path)


def test_course_saves_survey_prompt_questions_and_scale(tmp_path):
    studio = CoursewideStudio()

    def plan(analysis):
        result = analysis_plan(analysis)
        result["interactions"] = [{
            **result["interactions"][0], "id": "survey", "type": "survey",
            "title": "客户需求调研", "prompt": "请评估以下做法，真实案例请脱敏。",
            "questions": ["核对客户原话", "比较现场证据"],
            "answers": ["1 分", "2 分", "3 分", "4 分", "5 分"],
        }]
        return result

    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=plan, work_root=tmp_path)

    assert result["status"] == "partial"
    saved = studio.blocks[studio.created[0]]["metadata"]
    assert "请评估以下做法，真实案例请脱敏。" in saved["display_name"]
    assert [row["label"] for row in saved["questions"]] == ["核对客户原话", "比较现场证据"]
    assert [answer["label"] for answer in saved["answers"]] == ["1 分", "2 分", "3 分", "4 分", "5 分"]
    assert studio.published[UNIT] == {"published": True, "has_changes": False}


def test_survey_with_missing_saved_prompt_is_reported_failed(tmp_path):
    class DropsPrompt(CoursewideStudio):
        def configure_survey(self, parent, locator, fields):
            super().configure_survey(parent, locator, fields)
            self.blocks[locator]["metadata"]["display_name"] = "仅保留标题"

    studio = DropsPrompt()

    def plan(analysis):
        result = analysis_plan(analysis)
        result["interactions"] = [{**result["interactions"][0], "id": "survey", "type": "survey",
                                   "title": "评分", "prompt": "评估客户需求，请脱敏。",
                                   "questions": ["核对客户原话"], "answers": ["1 分", "3 分", "5 分"]}]
        return result

    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=plan, work_root=tmp_path)

    assert result["status"] == "partial"
    assert result["components"][0]["status"] == "failed"
    assert studio.published[UNIT]["published"]
    assert len(studio.created) == 1


def test_course_reads_survey_fields_from_actual_studio_response_shape(tmp_path):
    course = CoursewideStudio()

    class SurveyTransport(StudioTransport):
        def request(self, method, url, **kwargs):
            path = unquote(urlsplit(url).path)
            if "+type@survey+" not in path:
                return super().request(method, url, **kwargs)
            rest = path.removeprefix("/xblock/")
            if rest.endswith("/handler/studio_submit"):
                locator = rest.removesuffix("/handler/studio_submit")
                course.configure_survey(UNIT, locator, json.loads(kwargs["data"].decode("utf-8")))
                return Response({"result": "success"})
            if rest.endswith("/studio_view"):
                locator = rest.removesuffix("/studio_view")
                fields = course.get_block(locator)["metadata"]
                name = html.escape(fields.get("display_name", ""), quote=True)
                feedback = html.escape(fields.get("feedback", ""))
                return Response({"html": f'<input id="poll-display-name" value="{name}"><textarea id="poll-feedback-editor">{feedback}</textarea>'})
            block = course.get_block(rest)
            fields = block["metadata"]
            metadata = {
                "questions": [[a["key"], {"label": a["label"], "img": "", "img_alt": ""}] for a in fields.get("questions", [])],
                "answers": [[a["key"], a["label"]] for a in fields.get("answers", [])],
            }
            return Response({"id": rest, "category": "survey", "display_name": fields.get("display_name", ""), "metadata": metadata})

    studio = StudioClient(course_identity(URL), environ={"FIRA_SAAS_OP_COOKIE": "sessionid=test; csrftoken=csrf"},
                          session_factory=lambda: SurveyTransport(course))

    def plan(analysis):
        result = analysis_plan(analysis)
        result["interactions"] = [{**result["interactions"][0], "id": "survey", "type": "survey",
                                   "title": "评分", "prompt": "衡量客户需求，请脱敏。",
                                   "questions": ["收集原话", "核对证据"], "answers": ["1 分", "3 分", "5 分"]}]
        return result

    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=plan, work_root=tmp_path)

    assert result["status"] == "partial"
    assert course.published[UNIT]["published"]
    assert "衡量客户需求，请脱敏。" in course.get_block(course.created[0])["metadata"]["display_name"]


def test_course_saves_the_complete_discussion_question(tmp_path):
    studio = CoursewideStudio()

    def plan(analysis):
        result = analysis_plan(analysis)
        result["interactions"] = [{
            **result["interactions"][0], "id": "discussion", "type": "discussion",
            "title": "交流", "question": "分享如何判断客户需求，并对真实案例脱敏。",
        }]
        return result

    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=plan, work_root=tmp_path)

    assert result["status"] == "partial"
    saved = studio.blocks[studio.created[0]]["metadata"]
    assert "分享如何判断客户需求，并对真实案例脱敏。" in saved["display_name"]
    assert studio.published[UNIT]["published"]


def test_course_writes_and_reads_discussion_through_studio_handler(tmp_path):
    course = CoursewideStudio()

    class DiscussionTransport(StudioTransport):
        def request(self, method, url, **kwargs):
            path = unquote(urlsplit(url).path)
            if path == "/xblock/" and kwargs.get("json", {}).get("category") == "discussion":
                if kwargs["json"].get("type") != "discussion":
                    return Response({}, 400)
            if path.endswith("/handler/submit_studio_edits"):
                locator = path.removeprefix("/xblock/").removesuffix("/handler/submit_studio_edits")
                course.configure_discussion(UNIT, locator, json.loads(kwargs["data"].decode("utf-8")))
                return Response({"result": "success"})
            return super().request(method, url, **kwargs)

    studio = StudioClient(course_identity(URL), environ={"FIRA_SAAS_OP_COOKIE": "sessionid=test; csrftoken=csrf"},
                          session_factory=lambda: DiscussionTransport(course))

    def plan(analysis):
        result = analysis_plan(analysis)
        result["interactions"] = [{**result["interactions"][0], "id": "discussion", "type": "discussion",
                                   "title": "交流", "question": "讨论客户需求并脱敏。"}]
        return result

    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=plan, work_root=tmp_path)
    assert result["status"] == "partial"
    assert "讨论客户需求并脱敏。" in course.get_block(course.created[0])["metadata"]["display_name"]
    assert course.published[UNIT]["published"]


def test_course_saves_both_debate_views_and_boundaries(tmp_path):
    studio = CoursewideStudio()

    def plan(analysis):
        result = analysis_plan(analysis)
        result["interactions"] = [{
            **result["interactions"][0], "id": "debate", "type": "debate", "title": "如何判断需求",
            "scenario": "时间有限时先访谈还是先核对证据？", "boundary": "讨论时请对真实案例脱敏。",
            "positive_title": "先访谈", "positive_description": "先了解客户背景。",
            "negative_title": "先核对证据", "negative_description": "先验证已有证据。",
        }]
        return result

    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=plan, work_root=tmp_path)

    assert result["status"] == "partial"
    saved = studio.blocks[studio.created[0]]["metadata"]
    assert "时间有限时先访谈还是先核对证据？" in saved["debate_title"]
    assert "讨论时请对真实案例脱敏。" in saved["debate_title"]
    assert (saved["positive_title"], saved["positive_description"]) == ("先访谈", "先了解客户背景。")
    assert (saved["negative_title"], saved["negative_description"]) == ("先核对证据", "先验证已有证据。")
    assert studio.published[UNIT]["published"]


def test_course_reads_debate_fields_from_studio_editor(tmp_path):
    course = CoursewideStudio()

    class DebateTransport(StudioTransport):
        def request(self, method, url, **kwargs):
            path = unquote(urlsplit(url).path)
            if "+type@debate+" not in path:
                return super().request(method, url, **kwargs)
            rest = path.removeprefix("/xblock/")
            if rest.endswith("/handler/save_debate"):
                locator = rest.removesuffix("/handler/save_debate")
                course.configure_debate(UNIT, locator, json.loads(kwargs["data"].decode("utf-8")))
                return Response({"result": "success"})
            if rest.endswith("/studio_view"):
                locator = rest.removesuffix("/studio_view")
                fields = course.get_block(locator)["metadata"]
                inputs = ("display_name", "positive_title", "negative_title")
                textareas = ("debate_title", "positive_description", "negative_description")
                content = "".join(f'<input id="debate_edit_{k}" value="{html.escape(fields.get(k, ""), quote=True)}">' for k in inputs)
                content += "".join(f'<textarea id="debate_edit_{k}">{html.escape(fields.get(k, ""))}</textarea>' for k in textareas)
                return Response({"html": content})
            fields = course.get_block(rest)["metadata"]
            return Response({"id": rest, "category": "debate", "metadata": {"display_name": fields.get("display_name", "")}})

    studio = StudioClient(course_identity(URL), environ={"FIRA_SAAS_OP_COOKIE": "sessionid=test; csrftoken=csrf"},
                          session_factory=lambda: DebateTransport(course))

    def plan(analysis):
        result = analysis_plan(analysis)
        result["interactions"] = [{**result["interactions"][0], "id": "debate", "type": "debate", "title": "讨论优先级",
                                   "scenario": "先访谈还是先核对证据？", "boundary": "分享真实案例请脱敏。",
                                   "positive_title": "访谈", "positive_description": "了解背景。",
                                   "negative_title": "核对", "negative_description": "验证证据。"}]
        return result

    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=plan, work_root=tmp_path)
    assert result["status"] == "partial"
    saved = course.get_block(course.created[0])["metadata"]
    assert "分享真实案例请脱敏。" in saved["debate_title"]
    assert saved["positive_description"] == "了解背景。"
    assert saved["negative_description"] == "验证证据。"


def test_same_saved_plan_can_resume_after_its_own_interaction_and_sorting(tmp_path):
    studio = CoursewideStudio()
    saved_plan = None

    def first_analysis(analysis):
        nonlocal saved_plan
        saved_plan = analysis_plan(analysis)
        return saved_plan

    first = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=first_analysis, work_root=tmp_path)
    second = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=lambda _: saved_plan, work_root=tmp_path)

    assert first["status"] == "partial"
    assert second["status"] == "partial"
    assert len(studio.created) == 1
    assert studio.published[UNIT]["published"]


def test_cli_can_resume_directly_from_the_saved_plan(tmp_path, monkeypatch, capsys):
    studio = CoursewideStudio()
    first = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=analysis_plan, work_root=tmp_path)
    plan_path = str(next(tmp_path.rglob("plan.json")))
    assert first["status"] == "partial"
    monkeypatch.setattr(nlm_course_polish, "StudioClient", lambda _: studio)
    monkeypatch.setattr(nlm_course_polish, "FileMCP", lambda _: FakeMCP())
    monkeypatch.setattr(sys, "argv", ["nlm_course_polish", "run", URL, "--work-root", str(tmp_path), "--plan", plan_path])

    exit_code = nlm_course_polish.main()
    result = json.loads(capsys.readouterr().out)

    assert exit_code == 0 and result["status"] == "partial"
    assert len(studio.created) == 1


def test_saved_plan_rejects_changes_to_existing_course_content(tmp_path):
    studio = CoursewideStudio()
    saved_plan = None

    def first_analysis(analysis):
        nonlocal saved_plan
        saved_plan = analysis_plan(analysis)
        return saved_plan

    run_course(URL, mcp=FakeMCP(), studio=studio, analyze=first_analysis, work_root=tmp_path)
    studio.blocks[DISCUSSION]["metadata"]["display_name"] = "运营更新了原讨论"

    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=lambda _: saved_plan, work_root=tmp_path)

    assert result["status"] == "failed" and result["error"] == "invalid_plan"
    assert studio.blocks[DISCUSSION]["metadata"]["display_name"] == "运营更新了原讨论"
    assert len(studio.created) == 1


def test_reanalysis_cannot_replace_an_existing_action_id_and_duplicate_it(tmp_path):
    studio = CoursewideStudio()
    first = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=analysis_plan, work_root=tmp_path)

    def renamed_plan(analysis):
        result = analysis_plan(analysis)
        result["interactions"][0]["id"] = "renamed-poll"
        return result

    rerun = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=renamed_plan, work_root=tmp_path)

    assert first["status"] == "partial"
    assert rerun["status"] == "failed" and rerun["error"] == "invalid_plan"
    assert len(studio.created) == 1


def test_same_question_under_a_new_title_is_not_created_twice(tmp_path):
    studio = CoursewideStudio()

    def duplicate_plan(analysis):
        result = analysis_plan(analysis)
        result["interactions"].append({**result["interactions"][0], "id": "duplicate", "title": "另一个标题"})
        return result

    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=duplicate_plan, work_root=tmp_path)

    assert result["status"] == "failed" and result["error"] == "invalid_plan"
    assert not studio.created


def test_missing_saved_plan_with_existing_action_records_prevents_duplicate_creation(tmp_path):
    studio = CoursewideStudio()
    first = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=analysis_plan, work_root=tmp_path)
    plan_path = next(tmp_path.rglob("plan.json"))
    plan_path.unlink()

    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=analysis_plan, work_root=tmp_path)

    assert first["status"] == "partial"
    assert result["status"] == "failed" and result["error"] == "invalid_checkpoint"
    assert len(studio.created) == 1


def test_resume_does_not_overwrite_a_completed_interaction_changed_elsewhere(tmp_path):
    studio = CoursewideStudio()
    saved_plan = None

    def first_analysis(analysis):
        nonlocal saved_plan
        saved_plan = analysis_plan(analysis)
        return saved_plan

    run_course(URL, mcp=FakeMCP(), studio=studio, analyze=first_analysis, work_root=tmp_path)
    locator = studio.created[0]
    studio.blocks[locator]["metadata"]["question"] = "运营修改后的提问"

    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=lambda _: saved_plan, work_root=tmp_path)

    assert result["status"] == "partial"
    assert result["components"][0]["status"] == "unconfirmed"
    assert studio.blocks[locator]["metadata"]["question"] == "运营修改后的提问"
    assert len(studio.created) == 1


def test_saved_plan_can_recover_a_timed_out_creation_after_matching_readback(tmp_path):
    class TimeoutAfterCreate(CoursewideStudio):
        def create_block(self, parent, category):
            super().create_block(parent, category)
            raise TimeoutError("response lost")

    studio = TimeoutAfterCreate()
    saved_plan = None

    def first_analysis(analysis):
        nonlocal saved_plan
        saved_plan = analysis_plan(analysis)
        return saved_plan

    first = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=first_analysis, work_root=tmp_path)
    assert first["components"][0]["status"] == "unconfirmed"
    locator = studio.created[0]
    studio.blocks[locator]["metadata"] = {"display_name": "现场判断", "question": "工作中如何验证客户需求？真实案例请脱敏。",
                                          "answers": [{"label": "询问客户"}, {"label": "核对证据"}, {"label": "直接猜测"}],
                                          "min_selections": 1, "max_selections": 2}

    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=lambda _: saved_plan, work_root=tmp_path)

    assert result["status"] == "partial"
    assert result["components"][0]["locator"] == locator
    assert len(studio.created) == 1


def test_saved_plan_keeps_unconfirmed_creation_and_resumes_other_units_without_duplicates(tmp_path):
    class TimeoutAfterFirstCreate(TwoUnitsStudio):
        def create_block(self, parent, category):
            locator = super().create_block(parent, category)
            if parent == UNIT:
                raise TimeoutError("response lost")
            return locator

    studio = TimeoutAfterFirstCreate()
    saved_plan = None

    def first_analysis(analysis):
        nonlocal saved_plan
        saved_plan = two_units_plan(analysis)
        return saved_plan

    first = run_course(URL, mcp=TwoUnitsMCP(), studio=studio, analyze=first_analysis, work_root=tmp_path)
    second = run_course(URL, mcp=TwoUnitsMCP(), studio=studio, analyze=lambda _: saved_plan, work_root=tmp_path)

    assert first["status"] == second["status"] == "partial"
    assert [item["status"] for item in second["components"]] == ["unconfirmed", "complete"]
    assert len(studio.created) == 2
    studio.blocks[studio.created[0]]["metadata"] = {
        "display_name": "现场判断", "question": "工作中如何验证客户需求？真实案例请脱敏。",
        "answers": [{"label": "询问客户"}, {"label": "核对证据"}, {"label": "直接猜测"}],
        "min_selections": 1, "max_selections": 2,
    }
    recovered = run_course(URL, mcp=TwoUnitsMCP(), studio=studio, analyze=lambda _: saved_plan, work_root=tmp_path)
    assert recovered["status"] == "partial"
    assert len(studio.created) == 2
    assert studio.published[UNIT]["published"] and studio.published[UNIT_2]["published"]


def test_unconfirmed_creation_survives_other_interactions_in_the_same_unit(tmp_path):
    class TimeoutFirst(CoursewideStudio):
        def create_block(self, parent, category):
            locator = super().create_block(parent, category)
            if len(self.created) == 1:
                raise TimeoutError("response lost")
            return locator

    studio = TimeoutFirst()
    saved_plan = None

    def first_analysis(analysis):
        nonlocal saved_plan
        saved_plan = analysis_plan(analysis)
        saved_plan["interactions"].append({**saved_plan["interactions"][0], "id": "another-poll", "title": "第二个投票",
                                           "question": "哪些证据最难取得？真实案例请脱敏。"})
        return saved_plan

    first = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=first_analysis, work_root=tmp_path)
    second = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=lambda _: saved_plan, work_root=tmp_path)

    assert first["status"] == second["status"] == "partial"
    assert [item["status"] for item in second["components"]] == ["unconfirmed", "complete"]
    assert len(studio.created) == 2
    studio.blocks[studio.created[0]]["metadata"] = {
        "display_name": "现场判断", "question": "工作中如何验证客户需求？真实案例请脱敏。",
        "answers": [{"label": "询问客户"}, {"label": "核对证据"}, {"label": "直接猜测"}],
        "min_selections": 1, "max_selections": 2,
    }
    recovered = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=lambda _: saved_plan, work_root=tmp_path)
    assert recovered["status"] == "partial"
    assert len(studio.created) == 2


def test_failed_component_retries_after_other_units_and_both_are_published(tmp_path):
    class RetryAfterOtherUnit(TwoUnitsStudio):
        def configure_poll(self, parent, locator, fields):
            if parent == UNIT and len(self.created) < 2:
                raise RuntimeError("temporary configuration failure")
            super().configure_poll(parent, locator, fields)

    studio = RetryAfterOtherUnit()
    result = run_course(URL, mcp=TwoUnitsMCP(), studio=studio, analyze=two_units_plan, work_root=tmp_path)

    assert result["status"] == "partial"
    assert len(studio.created) == 2
    assert all(studio.blocks[locator]["metadata"]["question"] for locator in studio.created)
    assert studio.published[UNIT]["published"] and studio.published[UNIT_2]["published"]


def test_confirmed_publish_failure_is_retried_once_and_reconciled(tmp_path):
    class PublishSucceedsSecondTime(TwoUnitsStudio):
        def __init__(self):
            super().__init__()
            self.publish_calls = 0

        def publish_vertical(self, locator):
            if locator == UNIT:
                self.publish_calls += 1
                if self.publish_calls == 1:
                    return
            super().publish_vertical(locator)

    studio = PublishSucceedsSecondTime()
    result = run_course(URL, mcp=TwoUnitsMCP(), studio=studio, analyze=two_units_plan, work_root=tmp_path)

    publication = next(entry for entry in result["publications"] if entry["vertical"] == UNIT)
    assert publication["status"] == "complete"
    assert publication["attempts"] == 2
    assert studio.publish_calls == 2


@pytest.mark.parametrize(
    ("publish_success_after", "expected_status"),
    [(2, "unconfirmed"), (None, "failed")],
)
def test_explicit_publish_failure_retries_once_when_live_children_are_unknown(
        tmp_path, publish_success_after, expected_status):
    studio = UnknownLiveChildrenStudio(publish_success_after=publish_success_after)

    result = run_with_unknown_live_children(tmp_path, studio)

    publication = result["publications"][0]
    assert publication["status"] == expected_status
    assert publication["attempts"] == 2
    assert studio.publish_calls == 2


def test_successful_publish_flags_with_unknown_live_children_are_unconfirmed_without_retry(tmp_path):
    studio = UnknownLiveChildrenStudio(published_before={"published": True, "has_changes": False})

    result = run_with_unknown_live_children(tmp_path, studio)

    publication = result["publications"][0]
    assert publication["status"] == "unconfirmed"
    assert publication["attempts"] == 0
    assert studio.publish_calls == 0


def test_complete_publication_is_a_noop_on_recovery_run(tmp_path):
    class CountPublications(TwoUnitsStudio):
        def __init__(self):
            super().__init__()
            self.publish_calls = []

        def publish_vertical(self, locator):
            self.publish_calls.append(locator)
            super().publish_vertical(locator)

        def get_learner_block(self, locator):
            children = [child["id"] for child in self.find(locator)["child_info"]["children"]]
            return learner_vertical_html(locator, children)

    studio = CountPublications()
    first = run_course(URL, mcp=TwoUnitsMCP(), studio=studio, analyze=two_units_plan, work_root=tmp_path)
    first_calls = list(studio.publish_calls)
    second = run_course(URL, mcp=TwoUnitsMCP(), studio=studio, analyze=two_units_plan, work_root=tmp_path)

    assert first["status"] == "partial"
    assert first_calls == [UNIT, UNIT_2]
    assert studio.publish_calls == first_calls
    assert all(entry["attempts"] == 0 for entry in second["publications"])


@pytest.mark.parametrize("readback_issue", ["missing", "order"])
def test_publish_retries_when_readback_confirms_child_mismatch(tmp_path, readback_issue):
    class WrongLearnerOrderOnce(FakeStudio):
        def __init__(self):
            super().__init__()
            self.publish_calls = 0

        def get_learner_block(self, locator):
            children = [child["id"] for child in self.find(locator)["child_info"]["children"]]
            if locator == UNIT and self.publish_calls == 1:
                if readback_issue == "missing":
                    children.pop(0)
                else:
                    children.reverse()
            return learner_vertical_html(locator, children)

        def publish_vertical(self, locator):
            if locator == UNIT:
                self.publish_calls += 1
            super().publish_vertical(locator)

    studio = WrongLearnerOrderOnce()
    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=analysis_plan, work_root=tmp_path)

    publication = next(entry for entry in result["publications"] if entry["vertical"] == UNIT)
    assert publication["status"] == "complete"
    assert publication["attempts"] == 2
    assert studio.publish_calls == 2


def test_learner_read_timeout_after_publish_is_unconfirmed_without_retry(tmp_path):
    class LearnerReadTimesOut(FakeStudio):
        def __init__(self):
            super().__init__()
            self.publish_calls = 0

        def get_learner_block(self, locator):
            if self.publish_calls:
                raise WorkflowError("timeout", "学员端单元回读超时。")
            children = [child["id"] for child in self.find(locator)["child_info"]["children"]]
            return learner_vertical_html(locator, children)

        def publish_vertical(self, locator):
            self.publish_calls += 1
            super().publish_vertical(locator)

    studio = LearnerReadTimesOut()
    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=analysis_plan, work_root=tmp_path)

    publication = next(entry for entry in result["publications"] if entry["vertical"] == UNIT)
    assert publication["status"] == "unconfirmed"
    assert publication["attempts"] == 1
    assert publication["error"] == "timeout"
    assert publication["reason"] == "学员端单元回读超时。"
    assert studio.publish_calls == 1


def test_explicit_studio_failure_retries_once_when_learner_read_is_uncertain(tmp_path):
    class PublishStillPendingOnce(FakeStudio):
        def __init__(self):
            super().__init__()
            self.publish_calls = 0

        def get_learner_block(self, locator):
            if self.publish_calls == 1:
                raise WorkflowError("timeout", "学员端单元回读超时。")
            return super().get_learner_block(locator)

        def publish_vertical(self, locator):
            self.publish_calls += 1
            if self.publish_calls == 1:
                return
            super().publish_vertical(locator)

    studio = PublishStillPendingOnce()
    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=analysis_plan, work_root=tmp_path)

    publication = next(entry for entry in result["publications"] if entry["vertical"] == UNIT)
    assert publication["status"] == "complete"
    assert publication["attempts"] == 2
    assert studio.publish_calls == 2


def test_nested_vert_markup_is_not_counted_as_a_direct_child(tmp_path):
    class NestedChildMarkup(FakeStudio):
        def __init__(self):
            super().__init__()
            self.publish_calls = 0

        def get_learner_block(self, locator):
            children = self.rendered_children.get(locator, [])
            markup = learner_vertical_html(locator, children)
            if self.publish_calls and children:
                nested = loc("html", "nested-rendered-content")
                wrapper = f'data-id="{children[0]}"></div>'
                markup = markup.replace(
                    wrapper,
                    f'data-id="{children[0]}"><div class="vert vert-99" data-id="{nested}"></div></div>',
                    1,
                )
            return markup

        def publish_vertical(self, locator):
            self.publish_calls += 1
            super().publish_vertical(locator)

    studio = NestedChildMarkup()
    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=analysis_plan, work_root=tmp_path)

    publication = next(entry for entry in result["publications"] if entry["vertical"] == UNIT)
    assert publication["status"] == "complete"
    assert publication["attempts"] == 1
    assert studio.publish_calls == 1


@pytest.mark.parametrize("response_issue", ["duplicate", "empty"])
def test_empty_or_duplicate_learner_response_is_unconfirmed_without_retry(tmp_path, response_issue):
    class DuplicateChildMarkup(FakeStudio):
        def __init__(self):
            super().__init__()
            self.publish_calls = 0

        def get_learner_block(self, locator):
            if self.publish_calls and response_issue == "empty":
                return ""
            children = self.rendered_children.get(locator, [])
            if self.publish_calls and response_issue == "duplicate" and children:
                children = [*children, children[0]]
            return learner_vertical_html(locator, children)

        def publish_vertical(self, locator):
            self.publish_calls += 1
            super().publish_vertical(locator)

    studio = DuplicateChildMarkup()
    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=analysis_plan, work_root=tmp_path)

    publication = next(entry for entry in result["publications"] if entry["vertical"] == UNIT)
    assert publication["status"] == "unconfirmed"
    assert publication["attempts"] == 1
    expected_reason = "响应为空" if response_issue == "empty" else "结构不完整"
    assert expected_reason in publication["reason"]
    assert studio.publish_calls == 1


def test_missing_target_under_incomplete_published_parent_is_unconfirmed_without_publish(tmp_path):
    class TruncatedPublicationTree(FakeStudio):
        def __init__(self):
            super().__init__()
            self.publish_calls = []

        def get_course_publication_structure(self, course_id):
            tree = super().get_course_publication_structure(course_id)

            def truncate_parent(item):
                if item["id"] == SECTION:
                    item.pop("child_info", None)
                    item["has_children"] = True
                    return
                for child in item.get("child_info", {}).get("children", []):
                    truncate_parent(child)

            truncate_parent(tree)
            return tree

        def publish_vertical(self, locator):
            self.publish_calls.append(locator)
            super().publish_vertical(locator)

        def get_learner_block(self, locator):
            children = [child["id"] for child in self.find(locator)["child_info"]["children"]]
            return learner_vertical_html(locator, children)

    studio = TruncatedPublicationTree()
    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=analysis_plan, work_root=tmp_path)

    assert result["publications"][0]["status"] == "unconfirmed"
    assert result["publications"][0]["attempts"] == 0
    assert studio.publish_calls == []


def test_still_failing_component_is_reported_and_its_unit_is_published(tmp_path):
    class PersistentlyFailing(TwoUnitsStudio):
        def configure_poll(self, parent, locator, fields):
            if parent == UNIT:
                raise WorkflowError("permission", "无法保存")
            super().configure_poll(parent, locator, fields)

    studio = PersistentlyFailing()
    result = run_course(URL, mcp=TwoUnitsMCP(), studio=studio, analyze=two_units_plan, work_root=tmp_path)

    assert result["status"] == "partial"
    assert [component["status"] for component in result["components"]] == ["failed", "complete"]
    assert studio.published[UNIT]["published"] and studio.published[UNIT_2]["published"]
    assert len(studio.created) == 2


def test_unconfirmed_publication_does_not_block_other_units(tmp_path):
    class PublicationReadFailure(TwoUnitsStudio):
        reads = 0

        def __init__(self):
            super().__init__()
            self.publish_calls = []

        def get_course_publication_structure(self, course_id):
            self.reads += 1
            if self.reads == 1:
                raise WorkflowError("network", "发布状态回读失败")
            return super().get_course_publication_structure(course_id)

        def publish_vertical(self, locator):
            self.publish_calls.append(locator)
            super().publish_vertical(locator)

    studio = PublicationReadFailure()
    result = run_course(URL, mcp=TwoUnitsMCP(), studio=studio, analyze=two_units_plan, work_root=tmp_path)

    assert result["status"] == "partial"
    assert [entry["status"] for entry in result["publications"]] == ["unconfirmed", "complete"]
    assert UNIT not in studio.published and studio.published[UNIT_2]["published"]
    assert studio.publish_calls == [UNIT_2]


def test_publish_readback_failure_is_unconfirmed_without_retry(tmp_path):
    class ReadFailsAfterPublish(FakeStudio):
        def __init__(self):
            super().__init__()
            self.publish_calls = 0

        def get_course_publication_structure(self, course_id):
            if self.publish_calls:
                raise WorkflowError("network", "发布状态回读失败")
            return super().get_course_publication_structure(course_id)

        def publish_vertical(self, locator):
            self.publish_calls += 1
            super().publish_vertical(locator)

    studio = ReadFailsAfterPublish()
    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=analysis_plan, work_root=tmp_path)

    assert result["publications"][0]["status"] == "unconfirmed"
    assert result["publications"][0]["attempts"] == 1
    assert studio.publish_calls == 1


def test_publication_permission_failure_is_reported_and_other_unit_is_published(tmp_path):
    class PublicationForbidden(TwoUnitsStudio):
        def publish_vertical(self, locator):
            if locator == UNIT:
                raise WorkflowError("permission", "该单元无发布权限")
            super().publish_vertical(locator)

    studio = PublicationForbidden()
    result = run_course(URL, mcp=TwoUnitsMCP(), studio=studio, analyze=two_units_plan, work_root=tmp_path)

    assert result["status"] == "partial"
    assert result["publications"][0]["status"] == "failed"
    assert result["publications"][0]["error"] == "permission"
    assert studio.published[UNIT_2]["published"]


def test_ambiguous_target_is_skipped_while_other_unit_is_processed(tmp_path):
    duplicate = loc("vertical", "duplicate")

    class AmbiguousStudio(TwoUnitsStudio):
        def __init__(self):
            super().__init__()
            self.find(SECTION)["child_info"]["children"].append(node(duplicate, "赋能内容", []))

    class AmbiguousMCP(TwoUnitsMCP):
        def get_runtime_course_content(self, tenant, course_id):
            result = super().get_runtime_course_content(tenant, course_id)
            result["chapters"][0]["sections"][0]["verticals"].append({"block_location": duplicate, "name": "赋能内容", "blocks": []})
            return result

    studio = AmbiguousStudio()
    result = run_course(URL, mcp=AmbiguousMCP(), studio=studio, analyze=two_units_plan, work_root=tmp_path)

    assert result["status"] == "partial"
    assert [item["status"] for item in result["components"]] == ["skipped", "complete"]
    assert len(studio.created) == 1 and studio.published[UNIT_2]["published"]
    assert UNIT not in studio.published and duplicate not in studio.published


def test_unreadable_component_does_not_block_other_units_or_publication(tmp_path):
    class UnreadableFirst(TwoUnitsStudio):
        def get_block(self, locator):
            if self.created and locator == self.created[0]:
                raise WorkflowError("network", "组件回读失败")
            return super().get_block(locator)

    studio = UnreadableFirst()
    saved_plan = None

    def first_analysis(analysis):
        nonlocal saved_plan
        saved_plan = two_units_plan(analysis)
        return saved_plan

    result = run_course(URL, mcp=TwoUnitsMCP(), studio=studio, analyze=first_analysis, work_root=tmp_path)

    assert result["status"] == "partial"
    assert [component["status"] for component in result["components"]] == ["unconfirmed", "complete"]
    assert len(studio.created) == 2
    assert studio.published[UNIT]["published"] and studio.published[UNIT_2]["published"]
    rerun = run_course(URL, mcp=TwoUnitsMCP(), studio=studio, analyze=lambda _: saved_plan, work_root=tmp_path)
    assert rerun["status"] == "partial"
    assert [component["status"] for component in rerun["components"]] == ["unconfirmed", "complete"]
    assert len(studio.created) == 2


def test_course_saves_word_cloud_instructions_and_input_count(tmp_path):
    studio = CoursewideStudio()

    def plan(analysis):
        result = analysis_plan(analysis)
        result["interactions"] = [{
            **result["interactions"][0], "id": "cloud", "type": "word_cloud",
            "title": "客户需求", "instructions": "写出三个脱敏的需求关键词。", "num_inputs": 3,
        }]
        return result

    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=plan, work_root=tmp_path)

    assert result["status"] == "partial"
    saved = studio.blocks[studio.created[0]]["metadata"]
    assert saved["instructions"] == "写出三个脱敏的需求关键词。"
    assert saved["num_inputs"] == 3
    assert studio.published[UNIT]["published"]


def test_course_writes_word_cloud_metadata_through_studio(tmp_path):
    course = CoursewideStudio()

    class WordCloudTransport(StudioTransport):
        def request(self, method, url, **kwargs):
            path = unquote(urlsplit(url).path)
            if "+type@word_cloud+" in path and method == "POST":
                if kwargs.get("headers", {}).get("X-HTTP-Method-Override") != "PUT":
                    return Response({}, 400)
                locator = path.removeprefix("/xblock/")
                course.configure_word_cloud(UNIT, locator, kwargs["json"]["metadata"])
                return Response({"id": locator})
            return super().request(method, url, **kwargs)

    studio = StudioClient(course_identity(URL), environ={"FIRA_SAAS_OP_COOKIE": "sessionid=test; csrftoken=csrf"},
                          session_factory=lambda: WordCloudTransport(course))

    def plan(analysis):
        result = analysis_plan(analysis)
        result["interactions"] = [{**result["interactions"][0], "id": "cloud", "type": "word_cloud",
                                   "title": "需求词云", "instructions": "写两个脱敏关键词。", "num_inputs": 2}]
        return result

    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=plan, work_root=tmp_path)
    assert result["status"] == "partial"
    assert course.get_block(course.created[0])["metadata"]["num_inputs"] == 2
    assert course.published[UNIT]["published"]
