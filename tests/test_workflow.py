import copy
import json

import pytest

from scripts.course_polish import WorkflowError, _gallery_caption_fingerprint, run_course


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
POST_QUIZ_DISCUSSION = loc("discussion", "post_quiz_discussion")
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
            node(TRAINING, "在线训战", [node(PROBLEM, "原题"), node(POST_QUIZ_DISCUSSION, "题后固定讨论")]),
        ])])])
        self.blocks = {
            PROBLEM: {"id": PROBLEM, "data": QUESTION_XML, "metadata": {"markdown": "current question"}},
            DISCUSSION: {"id": DISCUSSION, "metadata": {"display_name": "已有讨论"}},
            POST_QUIZ_DISCUSSION: {"id": POST_QUIZ_DISCUSSION, "metadata": {"display_name": "题后固定讨论"}},
        }
        self.published = {}
        self.created = []
        self.deleted = []
        self.deleted_categories = []

    def get_course_structure(self, course_id):
        assert course_id == COURSE
        return copy.deepcopy(self.tree)

    def get_course_publication_structure(self, course_id):
        tree = copy.deepcopy(self.tree)

        def add_state(n):
            if n["category"] in {"vertical", "sequential"}:
                n.update(self.published.get(n["id"], {"published": False, "has_changes": True}))
            if n["category"] == "vertical":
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

    def create_block(self, parent, category):
        locator = loc(category, f"new{len(self.created) + 1}")
        self.find(parent)["child_info"]["children"].append(node(locator, "New"))
        self.blocks[locator] = {"id": locator, "metadata": {}}
        self.created.append(locator)
        return locator

    def delete_component(self, parent, locator, category):
        unit = self.find(parent)
        discussion = self.find(locator)
        assert unit is not None and discussion is not None
        assert discussion["category"] == category
        assert any(child["id"] == locator for child in unit["child_info"]["children"])
        unit["child_info"]["children"] = [child for child in unit["child_info"]["children"]
                                            if child["id"] != locator]
        self.blocks.pop(locator, None)
        self.deleted.append(locator)
        self.deleted_categories.append(category)

    def delete_discussion(self, parent, locator):
        self.delete_component(parent, locator, "discussion")

    def configure_poll(self, parent, locator, fields):
        self.blocks[locator]["metadata"] = copy.deepcopy(fields)
        self.find(locator)["display_name"] = fields["display_name"]

    def configure_survey(self, parent, locator, fields):
        self.configure_poll(parent, locator, fields)

    def configure_discussion(self, parent, locator, fields):
        metadata = copy.deepcopy(fields["values"])
        self.blocks[locator]["metadata"] = metadata
        self.find(locator)["display_name"] = metadata["display_name"]

    def configure_word_cloud(self, parent, locator, fields):
        self.configure_poll(parent, locator, fields)

    def configure_debate(self, parent, locator, fields):
        self.configure_poll(parent, locator, fields)

    def reorder_children(self, parent, children):
        current = self.find(parent)["child_info"]["children"]
        by_id = {child["id"]: child for child in current}
        assert set(children) == set(by_id)
        self.find(parent)["child_info"]["children"] = [by_id[item] for item in children]

    def publish_vertical(self, locator):
        self.published[locator] = {"published": True, "has_changes": False}

    def publish_sequential(self, locator):
        self.published[locator] = {"published": True, "has_changes": False}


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
        "interactions": [{"id": "lesson-poll", "section": SECTION, "vertical": TRAINING, "type": "voting",
                          "title": "现场判断", "question": "工作中如何验证客户需求？真实案例请脱敏。",
                          "answers": ["询问客户", "核对证据", "直接猜测"], "min_selections": 1, "max_selections": 2,
                          "basis": "The lesson explains evidence-led analysis."}],
    }


def test_question_content_read_failure_does_not_block_course_analysis(tmp_path):
    class UnreadableQuestion(FakeStudio):
        def get_block(self, locator):
            if locator == PROBLEM:
                raise AssertionError("Question content should not be read")
            return super().get_block(locator)

    studio = UnreadableQuestion()
    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=analysis_plan, work_root=tmp_path)

    assert result["status"] == "complete"
    assert studio.find(TRAINING)["child_info"]["children"][0]["id"] == PROBLEM
    assert studio.blocks[PROBLEM]["data"] == QUESTION_XML
    assert "exam" not in result
    assert "exam" not in json.loads(next(tmp_path.rglob("plan.json")).read_text(encoding="utf-8"))
    analysis_input = json.loads(next(tmp_path.rglob("analysis-input.json")).read_text(encoding="utf-8"))
    assert "questions" not in analysis_input
    assert analysis_input["training"][0]["children"] == [PROBLEM, POST_QUIZ_DISCUSSION]
    assert not list(tmp_path.rglob("source-questions.json"))


def test_existing_assignment_is_preserved_without_reading_its_content(tmp_path):
    assignment = loc("edx_sga", "assignment")

    class AssignmentStudio(FakeStudio):
        def __init__(self):
            super().__init__()
            self.find(TRAINING)["child_info"]["children"].insert(1, node(assignment, "现有组件"))
            self.blocks[assignment] = {"id": assignment, "data": "ASSIGNMENT_CONTENT_MUST_NOT_BE_READ"}
            self.assignment_reads = 0

        def get_block(self, locator):
            if locator == assignment:
                self.assignment_reads += 1
            return super().get_block(locator)

    studio = AssignmentStudio()
    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=analysis_plan, work_root=tmp_path)

    assert result["status"] == "complete"
    assert studio.assignment_reads == 0
    assert studio.find(assignment) is not None
    assert studio.blocks[assignment]["data"] == "ASSIGNMENT_CONTENT_MUST_NOT_BE_READ"
    assert [child["id"] for child in studio.find(TRAINING)["child_info"]["children"]] == [
        PROBLEM, assignment, studio.created[0],
    ]
    analysis = json.loads(next(tmp_path.rglob("analysis-input.json")).read_text(encoding="utf-8"))
    assert assignment in analysis["studio"]
    assert all(item["id"] != assignment for item in analysis["inventory"])
    assert "ASSIGNMENT_CONTENT_MUST_NOT_BE_READ" not in json.dumps(analysis)


def test_full_course_creates_verifies_orders_and_publishes_one_poll(tmp_path):
    studio = FakeStudio()
    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=analysis_plan,
                        work_root=tmp_path)

    assert result["status"] == "complete"
    assert len(studio.created) == 1
    poll = studio.created[0]
    assert studio.get_block(poll)["metadata"]["question"] == "工作中如何验证客户需求？真实案例请脱敏。"
    assert studio.get_block(poll)["metadata"]["max_selections"] == 2
    assert [n["id"] for n in studio.find(UNIT)["child_info"]["children"]] == [LESSON, SUMMARY, DISCUSSION]
    assert [n["id"] for n in studio.find(TRAINING)["child_info"]["children"]] == [PROBLEM, poll]
    assert studio.published[TRAINING] == {"published": True, "has_changes": False}
    assert studio.published[SECTION] == {"published": True, "has_changes": False}
    assert studio.find(TRAINING)["child_info"]["children"][0]["id"] == PROBLEM
    assert studio.blocks[PROBLEM]["data"] == QUESTION_XML
    assert "exam" not in result
    assert list(tmp_path.rglob("plan.json")) and not list(tmp_path.rglob("source-questions.json"))


def test_analysis_uses_live_mcp_and_current_studio_without_offline_structure(tmp_path):
    class RuntimeOnlyMCP:
        def get_lms_base(self, tenant):
            return "https://courses.uat.firacademy.com"

        def get_runtime_course_content(self, tenant, course_id):
            return FakeMCP().get_runtime_course_content(tenant, course_id)

    result = run_course(URL, mcp=RuntimeOnlyMCP(), studio=FakeStudio(), analyze=None, work_root=tmp_path)

    assert result["status"] == "analysis_required"
    analysis = json.loads(next(tmp_path.rglob("analysis-input.json")).read_text(encoding="utf-8"))
    assert "questions" not in analysis
    assert analysis["training"][0]["children"] == [PROBLEM, POST_QUIZ_DISCUSSION]
    assert any(item["id"] == POST_QUIZ_DISCUSSION and item["saved"]["metadata"]["display_name"] == "题后固定讨论"
               for item in analysis["inventory"])


def test_analysis_includes_other_teaching_units_and_fingerprints_them_without_quiz_content(tmp_path):
    extra_unit = loc("vertical", "extra_teaching")
    extra_lesson = loc("html", "extra_lesson")
    studio = FakeStudio()
    studio.find(SECTION)["child_info"]["children"].insert(
        1, node(extra_unit, "补充讲解", [node(extra_lesson, "讲解")])
    )

    class ExtraLessonMCP(FakeMCP):
        def __init__(self, text):
            self.text = text

        def get_runtime_course_content(self, tenant, course_id):
            runtime = super().get_runtime_course_content(tenant, course_id)
            runtime["chapters"][0]["sections"][0]["verticals"].insert(1, {
                "block_location": extra_unit, "name": "补充讲解", "blocks": [
                    {"category": "html", "name": "讲解", "text": self.text},
                    {"category": "problem", "name": "原题", "text": "QUIZ_CONTENT_MUST_NOT_BE_INCLUDED"},
                ],
            })
            return runtime

    first = run_course(URL, mcp=ExtraLessonMCP("额外的业务场景"), studio=studio,
                       analyze=None, work_root=tmp_path)
    assert first["status"] == "analysis_required"
    analysis = json.loads(next(tmp_path.rglob("analysis-input.json")).read_text(encoding="utf-8"))
    verticals = analysis["runtime"]["chapters"][0]["sections"][0]["verticals"]
    extra = next(vertical for vertical in verticals if vertical["block_location"] == extra_unit)
    assert extra["blocks"] == [{"category": "html", "name": "讲解", "text": "额外的业务场景"}]
    assert "QUIZ_CONTENT_MUST_NOT_BE_INCLUDED" not in json.dumps(analysis)

    stale_plan = analysis_plan(analysis)
    second = run_course(URL, mcp=ExtraLessonMCP("更新后的业务场景"), studio=studio,
                        analyze=lambda _: stale_plan, work_root=tmp_path)
    assert second["status"] == "failed"
    assert second["error"] == "invalid_plan"
    assert not studio.created and not studio.deleted and not studio.published



def test_two_stage_plan_rejects_reordered_gallery_captions(tmp_path):
    class GalleryMCP(FakeMCP):
        def __init__(self, reverse=False):
            self.reverse = reverse

        def get_runtime_course_content(self, tenant, course_id):
            runtime = super().get_runtime_course_content(tenant, course_id)
            captions = [
                {"category": "imagesgallery", "text": "First caption"},
                {"category": "imagesgallery", "text": "Second caption"},
            ]
            if self.reverse:
                captions.reverse()
            runtime["chapters"][0]["sections"][0]["verticals"][0]["blocks"].extend(captions)
            return runtime

    studio = FakeStudio()
    first = run_course(URL, mcp=GalleryMCP(), studio=studio, analyze=None, work_root=tmp_path)
    assert first["status"] == "analysis_required"
    snapshot = json.loads(next(tmp_path.rglob("analysis-input.json")).read_text(encoding="utf-8"))
    plan = analysis_plan(snapshot)
    plan["caption_fingerprint"] = _gallery_caption_fingerprint(snapshot["runtime"])

    captured = {}

    def return_stale_plan(current_analysis):
        captured["source_fingerprint"] = current_analysis["source_fingerprint"]
        return plan

    second = run_course(URL, mcp=GalleryMCP(reverse=True), studio=studio,
                        analyze=return_stale_plan, work_root=tmp_path)

    assert captured["source_fingerprint"] == snapshot["source_fingerprint"]
    assert second["status"] == "failed"
    assert second["error"] == "invalid_plan"
    assert not studio.created and not studio.deleted and not studio.published


def test_quiz_content_cannot_replace_missing_teaching_content(tmp_path):
    class MissingSummaryMCP(FakeMCP):
        def get_runtime_course_content(self, tenant, course_id):
            runtime = super().get_runtime_course_content(tenant, course_id)
            blocks = runtime["chapters"][0]["sections"][0]["verticals"][0]["blocks"]
            blocks[1] = {"category": "problem", "name": "原题", "text": "This is not teaching content."}
            return runtime

    studio = FakeStudio()
    result = run_course(URL, mcp=MissingSummaryMCP(), studio=studio, analyze=analysis_plan, work_root=tmp_path)
    assert result["status"] == "failed"
    assert result["error"] == "source_mismatch"
    assert not studio.created and not studio.published


def test_timeout_after_configuration_is_verified_and_rerun_does_not_duplicate(tmp_path):
    class TimeoutAfterSave(FakeStudio):
        def configure_poll(self, parent, locator, fields):
            super().configure_poll(parent, locator, fields)
            raise TimeoutError("response lost")

    studio = TimeoutAfterSave()
    kwargs = dict(mcp=FakeMCP(), studio=studio, analyze=analysis_plan, work_root=tmp_path)
    first = run_course(URL, **kwargs)
    second = run_course(URL, **kwargs)
    assert first["status"] == second["status"] == "complete"
    assert len(studio.created) == 1
    assert first["components"][0]["locator"] == second["components"][0]["locator"]
    assert studio.published[TRAINING]["has_changes"] is False


def test_unconfirmed_create_timeout_is_not_repeated_on_rerun(tmp_path):
    class TimeoutAfterCreate(FakeStudio):
        def create_block(self, parent, category):
            super().create_block(parent, category)
            raise TimeoutError("response lost")

    studio = TimeoutAfterCreate()
    kwargs = dict(mcp=FakeMCP(), studio=studio, analyze=analysis_plan, work_root=tmp_path)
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
    kwargs = dict(mcp=FakeMCP(), studio=studio, analyze=analysis_plan, work_root=tmp_path)
    first = run_course(URL, **kwargs)
    assert first["components"][0]["status"] == "unconfirmed"
    poll = studio.created[0]
    studio.blocks[poll]["metadata"] = {
        "display_name": "现场判断", "question": "工作中如何验证客户需求？真实案例请脱敏。",
        "answers": [{"label": "询问客户"}, {"label": "核对证据"}, {"label": "直接猜测"}],
        "min_selections": 1, "max_selections": 2,
    }
    recovered = run_course(URL, **kwargs)
    assert recovered["status"] == "complete"
    assert recovered["components"][0]["locator"] == poll
    assert len(studio.created) == 1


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


def test_nested_quiz_content_remains_in_the_training_unit_without_being_read(tmp_path):
    studio = FakeStudio()
    container = loc("library_content", "bank")
    studio.find(TRAINING)["child_info"]["children"] = [node(container, "题库", [node(PROBLEM, "原题")])]
    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=analysis_plan, work_root=tmp_path)
    assert result["status"] == "complete"
    assert studio.find(TRAINING)["child_info"]["children"][0]["id"] == container
    assert studio.find(PROBLEM) is not None
    assert studio.blocks[PROBLEM]["data"] == QUESTION_XML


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


def test_inaccessible_question_container_does_not_block_course_analysis(tmp_path):
    studio = FakeStudio()
    unknown = loc("library_content", "opaque")
    studio.find(TRAINING)["child_info"]["children"] = [node(unknown, "题库")]
    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=analysis_plan, work_root=tmp_path)
    assert result["status"] == "partial"
    assert result["components"][0]["status"] == "skipped"
    assert "无法确认" in result["components"][0]["reason"]
    assert studio.find(TRAINING)["child_info"]["children"][0]["id"] == unknown
    assert result["training_units"]["preserved"] == [TRAINING]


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


@pytest.mark.parametrize("extra_summaries", [0, 2])
def test_missing_or_ambiguous_summary_does_not_change_teaching_unit(tmp_path, extra_summaries):
    studio = FakeStudio()
    children = studio.find(UNIT)["child_info"]["children"]
    children[:] = [child for child in children if child["id"] != SUMMARY]
    children.extend(node(loc("html", f"summary{i}"), "本节要点") for i in range(extra_summaries))
    expected_children = copy.deepcopy(children)
    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=analysis_plan, work_root=tmp_path)
    assert result["status"] == "complete"
    assert [child["id"] for child in studio.find(UNIT)["child_info"]["children"]] == [
        child["id"] for child in expected_children
    ]
    assert len(studio.created) == 1
    assert studio.find(UNIT)["child_info"]["children"] == expected_children
    assert UNIT not in studio.published
    assert studio.published[TRAINING]["published"] is True
