import copy
import json
from datetime import datetime, timedelta, timezone

import pytest

from scripts.course_polish import WorkflowError, run_course


COURSE = "course-v1:FIRAx+101+20261101"
URL = f"https://studio.uat.firacademy.com/course/{COURSE}"
PREFIX = "block-v1:FIRAx+101+20261101"


def loc(category, name):
    return f"{PREFIX}+type@{category}+block@{name}"


ROOT = loc("course", "course")
CHAPTER = loc("chapter", "chapter")
SECTION = loc("sequential", "section")
UNIT = loc("vertical", "teaching")
TRAINING = loc("vertical", "training")
LESSON = loc("html", "lesson")
SUMMARY = loc("html", "summary")
DISCUSSION = loc("discussion", "discussion")
PROBLEM = loc("problem", "problem")
QUESTION_XML = """<problem><multiplechoiceresponse><label>What should be checked first?</label><choicegroup type="MultipleChoice"><choice correct="true">The customer need</choice><choice correct="false">A guess</choice></choicegroup><solution><p>Start with evidence.</p></solution></multiplechoiceresponse></problem>"""


def node(locator, name, children=None):
    category = locator.split("+type@")[1].split("+")[0]
    result = {"id": locator, "category": category, "display_name": name}
    if children is not None:
        result["child_info"] = {"children": children}
    return result


class FakeStudio:
    def __init__(self):
        self.tree = node(ROOT, "Course", [node(CHAPTER, "Chapter", [node(SECTION, "Lesson", [
            node(UNIT, "赋能内容", [node(LESSON, "讲解"), node(SUMMARY, "本节要点"), node(DISCUSSION, "已有讨论")]),
            node(TRAINING, "在线训战", [node(PROBLEM, "原题")]),
        ])])])
        self.blocks = {
            PROBLEM: {"id": PROBLEM, "data": QUESTION_XML, "metadata": {"markdown": "current question"}},
            DISCUSSION: {"id": DISCUSSION, "metadata": {"display_name": "已有讨论"}},
        }
        self.published = {}
        self.rendered_children = {}
        self.created = []

        def snapshot_units(item):
            if item["category"] == "vertical":
                self.rendered_children[item["id"]] = [child["id"] for child in item.get("child_info", {}).get("children", [])]
                return
            for child in item.get("child_info", {}).get("children", []):
                snapshot_units(child)

        snapshot_units(self.tree)

    def get_course_structure(self, course_id):
        assert course_id == COURSE
        return copy.deepcopy(self.tree)

    def get_course_publication_structure(self, course_id):
        tree = copy.deepcopy(self.tree)

        def add_state(n):
            if n["category"] == "vertical":
                n.update(self.published.get(n["id"], {"published": False, "has_changes": True}))
                n.pop("child_info", None)
                n["has_children"] = True
                return
            for child in n.get("child_info", {}).get("children", []):
                add_state(child)

        add_state(tree)
        return tree

    def find(self, locator):
        def search(n):
            if n["id"] == locator:
                return n
            for child in n.get("child_info", {}).get("children", []):
                found = search(child)
                if found:
                    return found
            return None

        return search(self.tree)

    def get_block(self, locator):
        return copy.deepcopy(self.blocks.get(locator, {"id": locator, "metadata": {}}))

    def get_learner_block(self, locator):
        children = self.rendered_children.get(locator, [])
        html = [f'<div class="xblock xblock-student_view-vertical" data-usage-id="{locator}" data-block-type="vertical">',
                '<div class="vert-mod">']
        html.extend(f'<div class="vert vert-{index}" data-id="{child}"></div>'
                    for index, child in enumerate(children))
        html.extend(["</div>", "</div>"])
        return "\n".join(html)

    def create_block(self, parent, category):
        locator = loc(category, f"new{len(self.created) + 1}")
        self.find(parent)["child_info"]["children"].append(node(locator, "New"))
        self.blocks[locator] = {"id": locator, "metadata": {}}
        self.created.append(locator)
        return locator

    def configure_poll(self, parent, locator, fields):
        self.blocks[locator]["metadata"] = copy.deepcopy(fields)
        self.find(locator)["display_name"] = fields["display_name"]

    def reorder_children(self, parent, children):
        current = self.find(parent)["child_info"]["children"]
        by_id = {child["id"]: child for child in current}
        assert set(children) == set(by_id)
        self.find(parent)["child_info"]["children"] = [by_id[item] for item in children]

    def publish_vertical(self, locator):
        self.published[locator] = {"published": True, "has_changes": False}
        unit = self.find(locator)
        self.rendered_children[locator] = [child["id"] for child in unit.get("child_info", {}).get("children", [])]


class FakeMCP:
    def get_lms_base(self, tenant):
        return "https://courses.uat.firacademy.com"

    def get_runtime_course_content(self, tenant, course_id):
        return {"course_id": COURSE, "name": "Course", "chapters": [
            {"block_location": CHAPTER, "name": "Chapter", "sections": [
                {"block_location": SECTION, "name": "Lesson", "verticals": [
                    {"block_location": UNIT, "name": "赋能内容", "blocks": [{"name": "讲解", "text": "Use evidence to understand customer needs."}, {"name": "本节要点", "text": "Review evidence."}]},
                    {"block_location": TRAINING, "name": "在线训战", "blocks": []},
                ]},
            ]},
        ]}

def analysis_plan(analysis):
    return {
        "source_fingerprint": analysis["source_fingerprint"],
        "course_analysis": {"facts": ["Use evidence to understand customer needs"], "inferences": [],
                            "sections": [{"section": SECTION, "goal": "Understand customer needs",
                                          "importance": "重点", "basis": "The lesson explains evidence-led analysis."}]},
        "interactions": [{"id": "lesson-poll", "section": SECTION, "vertical": UNIT, "type": "voting",
                          "title": "现场判断", "question": "工作中如何验证客户需求？真实案例请脱敏。",
                          "answers": ["询问客户", "核对证据", "直接猜测"], "min_selections": 1, "max_selections": 2,
                          "basis": "The lesson explains evidence-led analysis."}],
        "exam": {"selected": [q["id"] for q in analysis["questions"][:1]], "excluded": []},
    }


def test_full_course_creates_verifies_orders_and_publishes_one_poll(tmp_path):
    studio = FakeStudio()
    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=analysis_plan,
                        work_root=tmp_path, now=lambda: datetime(2026, 11, 27, tzinfo=timezone.utc))

    assert result["status"] == "partial"
    assert len(studio.created) == 1
    poll = studio.created[0]
    assert studio.get_block(poll)["metadata"]["question"] == "工作中如何验证客户需求？真实案例请脱敏。"
    assert studio.get_block(poll)["metadata"]["max_selections"] == 2
    assert [n["id"] for n in studio.find(UNIT)["child_info"]["children"]] == [LESSON, DISCUSSION, poll, SUMMARY]
    assert studio.published[UNIT] == {"published": True, "has_changes": False}
    assert result["exam"]["selected"][0]["prompt"] == "What should be checked first?"
    assert result["exam"]["selected"][0]["options"][0]["correct"] is True
    assert result["exam"]["selected"][0]["solution"] == "Start with evidence."
    assert result["exam"]["selected"][0]["source_reconciliation"] == "studio_current"
    assert list(tmp_path.rglob("plan.json")) and list(tmp_path.rglob("source-questions.json"))


def test_analysis_uses_live_mcp_and_current_studio_without_offline_structure(tmp_path):
    class RuntimeOnlyMCP:
        def get_lms_base(self, tenant):
            return "https://courses.uat.firacademy.com"

        def get_runtime_course_content(self, tenant, course_id):
            return FakeMCP().get_runtime_course_content(tenant, course_id)

    result = run_course(URL, mcp=RuntimeOnlyMCP(), studio=FakeStudio(), analyze=None, work_root=tmp_path)

    assert result["status"] == "analysis_required"
    analysis = json.loads(next(tmp_path.rglob("analysis-input.json")).read_text(encoding="utf-8"))
    assert analysis["questions"][0]["prompt"] == "What should be checked first?"
    assert analysis["questions"][0]["options"][0] == {"text": "The customer need", "correct": True}
    assert any(item["id"] == DISCUSSION and item["saved"]["metadata"]["display_name"] == "已有讨论"
               for item in analysis["inventory"])


def test_unreadable_question_stops_before_analysis_or_writes(tmp_path):
    studio = FakeStudio()
    studio.blocks[PROBLEM]["data"] = ""

    def must_not_analyze(_):
        raise AssertionError("Incomplete source questions must not reach analysis")

    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=must_not_analyze,
                        work_root=tmp_path, now=lambda: datetime(2026, 11, 27, tzinfo=timezone.utc))

    assert result["status"] == "needs_question_decision"
    assert result["message"] == "无法获取原课程的习题组件内容"
    assert result["incomplete"] == [PROBLEM]
    assert not studio.created and not studio.published
    assert studio.find(TRAINING) is not None
    assert not list(tmp_path.rglob("plan.json"))


def test_continue_on_unreadable_question_publishes_interaction_and_preserves_training(tmp_path):
    studio = FakeStudio()
    studio.blocks[PROBLEM]["data"] = ""
    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=analysis_plan,
                        decide=lambda context: "continue", work_root=tmp_path,
                        now=lambda: datetime(2026, 11, 27, tzinfo=timezone.utc))

    assert result["status"] == "complete"
    assert result["exam"]["skipped"] is True
    assert result["exam"]["preserved_units"] == [TRAINING]
    assert studio.find(TRAINING) is not None
    assert studio.published[UNIT]["published"] is True


def test_wait_rechecks_after_hour_and_asks_again_if_still_unreadable(tmp_path):
    studio = FakeStudio()
    studio.blocks[PROBLEM]["data"] = ""
    current = datetime(2026, 11, 27, tzinfo=timezone.utc)
    clock = lambda: current
    first = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=analysis_plan,
                       decide=lambda context: "wait", work_root=tmp_path, now=clock)
    assert first["status"] == "waiting_for_refresh"
    assert first["retry_at"] == (current + timedelta(hours=1)).isoformat()

    current += timedelta(minutes=59)
    before = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=analysis_plan,
                        work_root=tmp_path, now=clock)
    assert before["status"] == "waiting_for_refresh"
    assert not studio.created and not studio.published

    current += timedelta(minutes=1)
    retry = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=analysis_plan,
                       work_root=tmp_path, now=clock)
    assert retry["status"] == "needs_question_decision"
    assert not studio.created and not studio.published

    studio.blocks[PROBLEM]["data"] = QUESTION_XML
    fixed = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=analysis_plan,
                       work_root=tmp_path, now=clock)
    assert fixed["status"] == "partial"
    assert len(studio.created) == 1


def test_timeout_after_configuration_is_verified_and_rerun_does_not_duplicate(tmp_path):
    class TimeoutAfterSave(FakeStudio):
        def configure_poll(self, parent, locator, fields):
            super().configure_poll(parent, locator, fields)
            raise TimeoutError("response lost")

    studio = TimeoutAfterSave()
    kwargs = dict(mcp=FakeMCP(), studio=studio, analyze=analysis_plan, work_root=tmp_path,
                  now=lambda: datetime(2026, 11, 27, tzinfo=timezone.utc))
    first = run_course(URL, **kwargs)
    second = run_course(URL, **kwargs)
    assert first["status"] == second["status"] == "partial"
    assert len(studio.created) == 1
    assert first["components"][0]["locator"] == second["components"][0]["locator"]
    assert studio.published[UNIT]["has_changes"] is False


def test_unconfirmed_create_timeout_is_not_repeated_on_rerun(tmp_path):
    class TimeoutAfterCreate(FakeStudio):
        def create_block(self, parent, category):
            super().create_block(parent, category)
            raise TimeoutError("response lost")

    studio = TimeoutAfterCreate()
    kwargs = dict(mcp=FakeMCP(), studio=studio, analyze=analysis_plan, work_root=tmp_path,
                  now=lambda: datetime(2026, 11, 27, tzinfo=timezone.utc))
    first = run_course(URL, **kwargs)
    second = run_course(URL, **kwargs)
    assert first["status"] == second["status"] == "partial"
    assert first["components"][0]["status"] == second["components"][0]["status"] == "unconfirmed"
    assert len(studio.created) == 1
    assert studio.find(TRAINING) is not None


def test_uncertain_create_can_be_confirmed_from_later_matching_readback(tmp_path):
    class TimeoutAfterCreate(FakeStudio):
        def create_block(self, parent, category):
            super().create_block(parent, category)
            raise TimeoutError("response lost")

    studio = TimeoutAfterCreate()
    kwargs = dict(mcp=FakeMCP(), studio=studio, analyze=analysis_plan, work_root=tmp_path,
                  now=lambda: datetime(2026, 11, 27, tzinfo=timezone.utc))
    first = run_course(URL, **kwargs)
    assert first["components"][0]["status"] == "unconfirmed"
    poll = studio.created[0]
    studio.blocks[poll]["metadata"] = {
        "display_name": "现场判断", "question": "工作中如何验证客户需求？真实案例请脱敏。",
        "answers": [{"label": "询问客户"}, {"label": "核对证据"}, {"label": "直接猜测"}],
        "min_selections": 1, "max_selections": 2,
    }
    recovered = run_course(URL, **kwargs)
    assert recovered["status"] == "partial"
    assert recovered["components"][0]["locator"] == poll
    assert len(studio.created) == 1


def test_continue_decision_survives_the_host_analysis_step(tmp_path):
    studio = FakeStudio()
    studio.blocks[PROBLEM]["data"] = ""
    kwargs = dict(mcp=FakeMCP(), studio=studio, work_root=tmp_path,
                  now=lambda: datetime(2026, 11, 27, tzinfo=timezone.utc))
    prepared = run_course(URL, **kwargs, analyze=None, decide=lambda context: "continue")
    assert prepared["status"] == "analysis_required"
    completed = run_course(URL, **kwargs, analyze=analysis_plan)
    assert completed["status"] == "complete"
    assert completed["exam"]["skipped"] is True
    assert studio.find(TRAINING) is not None


def test_missing_runtime_teaching_unit_stops_before_analysis_and_writes(tmp_path):
    class MissingLesson(FakeMCP):
        def get_runtime_course_content(self, tenant, course_id):
            runtime = super().get_runtime_course_content(tenant, course_id)
            runtime["chapters"][0]["sections"][0]["verticals"] = [
                v for v in runtime["chapters"][0]["sections"][0]["verticals"] if v["block_location"] != UNIT
            ]
            return runtime

    studio = FakeStudio()
    result = run_course(URL, mcp=MissingLesson(), studio=studio, analyze=analysis_plan, work_root=tmp_path)
    assert result["status"] == "failed"
    assert result["error"] == "source_mismatch"
    assert not studio.created and not studio.published


def test_questions_nested_inside_training_are_not_misreported_as_absent(tmp_path):
    studio = FakeStudio()
    container = loc("library_content", "bank")
    studio.find(TRAINING)["child_info"]["children"] = [node(container, "题库", [node(PROBLEM, "原题")])]
    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=analysis_plan, work_root=tmp_path)
    assert result["status"] == "partial"
    assert result["exam"]["selected"][0]["source_locator"] == PROBLEM
    assert result["exam"]["selected"][0]["source_vertical"] == TRAINING


def test_permission_rejection_is_reported_as_permission_not_missing_questions(tmp_path):
    class ForbiddenCreate(FakeStudio):
        def create_block(self, parent, category):
            raise WorkflowError("permission", "Studio 拒绝写入。")

    studio = ForbiddenCreate()
    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=analysis_plan, work_root=tmp_path)
    assert result["status"] == "partial"
    assert result["components"][0]["status"] == "failed"
    assert result["components"][0]["error"] == "permission"
    assert not studio.created


def test_unreadable_training_container_is_not_treated_as_zero_questions(tmp_path):
    studio = FakeStudio()
    unknown = loc("library_content", "opaque")
    studio.find(TRAINING)["child_info"]["children"] = [node(unknown, "题库")]
    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=analysis_plan, work_root=tmp_path)
    assert result["status"] == "needs_question_decision"
    assert result["no_questions"] is False
    assert result["incomplete"] == [unknown]
    assert result["incomplete_reasons"][unknown] == {
        "error": "unknown_component_type",
        "reason": "未知组件类型，无法确认是否包含题目内容。",
    }
    assert not studio.created and not studio.published


@pytest.mark.parametrize(
    ("response", "error", "reason"),
    [
        ([], "component_response", "Studio 原题组件响应格式无法识别。"),
        ({"id": loc("problem", "different"), "data": QUESTION_XML},
         "component_locator", "Studio 返回的组件 locator 与请求不一致。"),
    ],
)
def test_question_gate_reports_unreadable_studio_component_response(tmp_path, response, error, reason):
    class InvalidQuestionResponse(FakeStudio):
        def get_block(self, locator):
            if locator == PROBLEM:
                return response
            return super().get_block(locator)

    studio = InvalidQuestionResponse()
    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=analysis_plan, work_root=tmp_path)

    assert result["status"] == "needs_question_decision"
    assert result["incomplete"] == [PROBLEM]
    assert result["incomplete_reasons"][PROBLEM] == {"error": error, "reason": reason}
    assert not studio.created and not studio.published


def test_incomplete_course_analysis_cannot_trigger_writes(tmp_path):
    def incomplete(analysis):
        plan = analysis_plan(analysis)
        plan.pop("course_analysis", None)
        return plan

    studio = FakeStudio()
    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=incomplete, work_root=tmp_path)
    assert result["status"] == "failed"
    assert result["error"] == "invalid_plan"
    assert not studio.created and not studio.published


def test_fewer_than_ten_usable_questions_are_all_selected(tmp_path):
    studio = FakeStudio()
    response = QUESTION_XML.removeprefix("<problem>").removesuffix("</problem>")
    studio.blocks[PROBLEM]["data"] = "<problem>" + response + response.replace("checked first", "checked next") + "</problem>"

    def too_few(analysis):
        plan = analysis_plan(analysis)
        plan["exam"]["excluded"] = [{"id": analysis["questions"][1]["id"], "kind": "not_selected", "reason": "留作备选"}]
        return plan

    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=too_few, work_root=tmp_path)
    assert result["status"] == "failed"
    assert result["error"] == "invalid_plan"
    assert not studio.created and not studio.published


def test_missing_answer_marker_is_an_incomplete_original_question(tmp_path):
    studio = FakeStudio()
    studio.blocks[PROBLEM]["data"] = QUESTION_XML.replace(' correct="false"', "", 1)
    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=analysis_plan, work_root=tmp_path)
    assert result["status"] == "needs_question_decision"
    assert result["incomplete"] == [PROBLEM]
    assert not studio.created and not studio.published


@pytest.mark.parametrize("extra_summaries", [0, 2])
def test_missing_or_ambiguous_summary_does_not_block_poll_or_publication(tmp_path, extra_summaries):
    studio = FakeStudio()
    children = studio.find(UNIT)["child_info"]["children"]
    children[:] = [child for child in children if child["id"] != SUMMARY]
    children.extend(node(loc("html", f"summary{i}"), "本节要点") for i in range(extra_summaries))
    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=analysis_plan, work_root=tmp_path)
    assert result["status"] == "partial"
    assert result["components"][0]["summary"] == "skipped"
    assert len(studio.created) == 1
    assert studio.published[UNIT]["published"] is True
