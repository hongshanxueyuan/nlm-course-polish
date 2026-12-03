import copy

from tests.test_workflow import (
    DISCUSSION, PROBLEM, SECTION, TRAINING, UNIT, URL, FakeMCP, FakeStudio, analysis_plan, loc,
    run_course,
)


POST_QUIZ_DISCUSSION = loc("discussion", "post_quiz_discussion")
EARLIER_POST_QUIZ_DISCUSSION = loc("discussion", "earlier_post_quiz_discussion")
PRE_QUIZ_DISCUSSION = loc("discussion", "pre_quiz_discussion")
EXISTING_POLL = loc("poll", "existing_post_quiz_poll")
COURSE_SATISFACTION = loc("course_satisfaction", "post_quiz_satisfaction")


class PostQuizStudio(FakeStudio):
    def __init__(self):
        super().__init__()
        children = self.find(TRAINING)["child_info"]["children"]
        children[:] = [child for child in children if child["id"] != POST_QUIZ_DISCUSSION]
        children[:0] = [
            {"id": PRE_QUIZ_DISCUSSION, "category": "discussion", "display_name": "练习前讨论"},
        ]
        children.extend([
            {"id": EARLIER_POST_QUIZ_DISCUSSION, "category": "discussion", "display_name": "较早的题后讨论"},
            {"id": EXISTING_POLL, "category": "poll", "display_name": "原有题后投票"},
            {"id": POST_QUIZ_DISCUSSION, "category": "discussion", "display_name": "最后的固定讨论"},
        ])
        self.blocks.update({
            PRE_QUIZ_DISCUSSION: {"id": PRE_QUIZ_DISCUSSION, "metadata": {"display_name": "练习前讨论"}},
            EARLIER_POST_QUIZ_DISCUSSION: {"id": EARLIER_POST_QUIZ_DISCUSSION, "metadata": {"display_name": "较早的题后讨论"}},
            EXISTING_POLL: {"id": EXISTING_POLL, "metadata": {"display_name": "原有题后投票"}},
            POST_QUIZ_DISCUSSION: {"id": POST_QUIZ_DISCUSSION, "metadata": {"display_name": "最后的固定讨论"}},
        })


def post_quiz_plan(analysis):
    plan = analysis_plan(analysis)
    plan["interactions"][0]["vertical"] = TRAINING
    return plan


def post_quiz_discussion_plan(analysis):
    plan = post_quiz_plan(analysis)
    item = plan["interactions"][0]
    item.update({"type": "discussion", "title": "新题后讨论",
                 "question": "请根据课程中的方法说明下一步判断。"})
    item.pop("answers")
    item.pop("min_selections")
    item.pop("max_selections")
    return plan


def two_interaction_plan(analysis):
    plan = post_quiz_plan(analysis)
    second = copy.deepcopy(plan["interactions"][0])
    second.update({"id": "lesson-word-cloud", "type": "word_cloud", "title": "关键词回顾",
                   "instructions": "用关键词概括本节的判断依据。", "num_inputs": 2,
                   "basis": "The lesson uses evidence-led analysis for a separate retrieval goal."})
    for key in ("question", "answers", "min_selections", "max_selections"):
        second.pop(key, None)
    plan["interactions"].append(second)
    return plan


def test_run_course_replaces_only_last_post_quiz_discussion_and_appends_new_interaction(tmp_path):
    studio = PostQuizStudio()
    original_training_children = [
        PRE_QUIZ_DISCUSSION,
        PROBLEM,
        EARLIER_POST_QUIZ_DISCUSSION,
        EXISTING_POLL,
        POST_QUIZ_DISCUSSION,
    ]
    original_teaching_children = [child["id"] for child in studio.find(UNIT)["child_info"]["children"]]
    original_quiz = studio.get_block(PROBLEM)

    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=post_quiz_plan, work_root=tmp_path)

    assert result["status"] == "complete"
    assert [child["id"] for child in studio.find(TRAINING)["child_info"]["children"]] == [
        PRE_QUIZ_DISCUSSION,
        PROBLEM,
        EARLIER_POST_QUIZ_DISCUSSION,
        EXISTING_POLL,
        studio.created[0],
    ]
    assert original_training_children[-1] not in [
        child["id"] for child in studio.find(TRAINING)["child_info"]["children"]
    ]
    assert [child["id"] for child in studio.find(UNIT)["child_info"]["children"]] == original_teaching_children
    assert studio.get_block(PROBLEM) == original_quiz
    assert studio.published[TRAINING] == {"published": True, "has_changes": False}
    assert result["components"][0]["type"] == "voting"
    assert result["components"][0]["order"] == 1


def test_run_course_fills_empty_post_quiz_slot(tmp_path):
    studio = PostQuizStudio()
    children = studio.find(TRAINING)["child_info"]["children"]
    children[:] = [child for child in children if child["id"] in {PRE_QUIZ_DISCUSSION, PROBLEM}]
    studio.blocks.pop(EARLIER_POST_QUIZ_DISCUSSION, None)
    studio.blocks.pop(EXISTING_POLL, None)
    studio.blocks.pop(POST_QUIZ_DISCUSSION, None)

    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=post_quiz_plan, work_root=tmp_path)

    assert result["status"] == "complete"
    assert [child["id"] for child in studio.find(TRAINING)["child_info"]["children"]] == [
        PRE_QUIZ_DISCUSSION, PROBLEM, studio.created[0],
    ]
    assert result["components"][0]["operation"] == "supplement"
    assert studio.deleted == []
    assert studio.published[SECTION] == {"published": True, "has_changes": False}


def test_run_course_preserves_existing_non_discussion_post_quiz_interaction(tmp_path):
    studio = PostQuizStudio()
    children = studio.find(TRAINING)["child_info"]["children"]
    children[:] = [child for child in children if child["id"] in {PRE_QUIZ_DISCUSSION, PROBLEM, EXISTING_POLL}]
    studio.blocks.pop(EARLIER_POST_QUIZ_DISCUSSION, None)
    studio.blocks.pop(POST_QUIZ_DISCUSSION, None)
    original_children = [child["id"] for child in children]

    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=post_quiz_plan, work_root=tmp_path)

    assert result["status"] == "complete"
    assert result["components"][0]["status"] == "skipped"
    assert result["components"][0]["no_op"] is True
    assert [child["id"] for child in studio.find(TRAINING)["child_info"]["children"]] == original_children
    assert studio.created == []
    assert studio.deleted == []
    assert studio.published == {}


def test_run_course_treats_post_quiz_satisfaction_survey_as_existing_interaction(tmp_path):
    studio = PostQuizStudio()
    children = studio.find(TRAINING)["child_info"]["children"]
    children[:] = [child for child in children if child["id"] in {PRE_QUIZ_DISCUSSION, PROBLEM}]
    children.append({"id": COURSE_SATISFACTION, "category": "course_satisfaction",
                     "display_name": "课程满意度调查"})
    studio.blocks[COURSE_SATISFACTION] = {
        "id": COURSE_SATISFACTION, "metadata": {"display_name": "课程满意度调查"},
    }
    original_children = [child["id"] for child in children]

    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=post_quiz_plan, work_root=tmp_path)

    assert result["status"] == "complete"
    assert result["components"][0]["status"] == "skipped"
    assert result["components"][0]["no_op"] is True
    assert "已有非讨论互动" in result["components"][0]["reason"]
    assert [child["id"] for child in studio.find(TRAINING)["child_info"]["children"]] == original_children
    assert studio.created == []
    assert studio.deleted == []
    assert studio.published == {}


def test_run_course_skips_when_quiz_boundary_cannot_be_located(tmp_path):
    studio = PostQuizStudio()
    children = studio.find(TRAINING)["child_info"]["children"]
    children[:] = [child for child in children if child["id"] != PROBLEM]
    studio.blocks.pop(PROBLEM, None)

    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=post_quiz_plan, work_root=tmp_path)

    assert result["status"] == "partial"
    assert result["components"][0]["status"] == "skipped"
    assert "小测验" in result["components"][0]["reason"]
    assert POST_QUIZ_DISCUSSION in [child["id"] for child in studio.find(TRAINING)["child_info"]["children"]]
    assert studio.created == []
    assert studio.deleted == []
    assert studio.published == {}


def test_run_course_appends_two_interactions_in_plan_order(tmp_path):
    studio = PostQuizStudio()

    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=two_interaction_plan, work_root=tmp_path)

    children = [child["id"] for child in studio.find(TRAINING)["child_info"]["children"]]
    assert result["status"] == "complete"
    assert [item["order"] for item in result["components"]] == [1, 2]
    assert [item["type"] for item in result["components"]] == ["voting", "word_cloud"]
    assert children[-2:] == studio.created
    assert studio.published[TRAINING] == {"published": True, "has_changes": False}


def test_replacement_with_a_new_discussion_is_idempotent_after_rerun(tmp_path):
    studio = PostQuizStudio()
    kwargs = dict(mcp=FakeMCP(), studio=studio, analyze=post_quiz_discussion_plan, work_root=tmp_path)

    first = run_course(URL, **kwargs)
    second = run_course(URL, **kwargs)

    assert first["status"] == second["status"] == "complete"
    assert len(studio.created) == 1
    assert studio.deleted == [POST_QUIZ_DISCUSSION]
    children = [child["id"] for child in studio.find(TRAINING)["child_info"]["children"]]
    assert POST_QUIZ_DISCUSSION not in children
    assert children[-1] == studio.created[0]
    assert second["components"][0]["replaced_discussion"] == POST_QUIZ_DISCUSSION
    assert second["publications"][0]["attempts"] == 0
