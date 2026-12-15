import copy
import json
from pathlib import Path
import threading
import time

from scripts.course_polish import WorkflowError, _gallery_caption_fingerprint, _post_quiz_signature
from tests.test_workflow import (
    DISCUSSION, PROBLEM, SECTION, TRAINING, UNIT, URL, FakeMCP, FakeStudio, analysis_plan, loc,
    node, run_course,
)


POST_QUIZ_DISCUSSION = loc("discussion", "post_quiz_discussion")
EARLIER_POST_QUIZ_DISCUSSION = loc("discussion", "earlier_post_quiz_discussion")
PRE_QUIZ_DISCUSSION = loc("discussion", "pre_quiz_discussion")
EXISTING_POLL = loc("poll", "existing_post_quiz_poll")
COURSE_SATISFACTION = loc("course_satisfaction", "post_quiz_satisfaction")
POST_QUIZ_ASSIGNMENT = loc("edx_sga", "post_quiz_assignment")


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


def aggregate_plan(analysis, status, reason=""):
    plan = post_quiz_plan(analysis)
    plan.update({
        "artifact_owner": "course-polish-coordinator",
        "analysis_status": "partial" if status not in {"not_target", "overview", "no_structural_pair"} else "complete",
        "caption_fingerprint": _gallery_caption_fingerprint(analysis["runtime"]),
        "section_statuses": [{
            "chapter": analysis["studio"][SECTION]["parent"],
            "section": SECTION,
            "status": status,
            "reason": reason,
            "interaction_ids": [],
        }],
        "interactions": [],
    })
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


def test_run_course_replaces_all_post_quiz_interactions_and_appends_new_interaction(tmp_path):
    studio = PostQuizStudio()
    original_teaching_children = [child["id"] for child in studio.find(UNIT)["child_info"]["children"]]
    original_quiz = studio.get_block(PROBLEM)

    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=post_quiz_plan, work_root=tmp_path)

    assert result["status"] == "complete"
    assert [child["id"] for child in studio.find(TRAINING)["child_info"]["children"]] == [
        PRE_QUIZ_DISCUSSION, PROBLEM, studio.created[0],
    ]
    assert studio.deleted == [EARLIER_POST_QUIZ_DISCUSSION, EXISTING_POLL, POST_QUIZ_DISCUSSION]
    assert [child["id"] for child in studio.find(UNIT)["child_info"]["children"]] == original_teaching_children
    assert studio.get_block(PROBLEM) == original_quiz
    assert studio.published[TRAINING] == {"published": True, "has_changes": False}
    assert result["components"][0]["type"] == "voting"
    assert result["components"][0]["order"] == 1


def test_run_course_replaces_every_post_quiz_interaction_and_preserves_other_order(tmp_path):
    studio = PostQuizStudio()
    children = studio.find(TRAINING)["child_info"]["children"]
    children.insert(3, {"id": POST_QUIZ_ASSIGNMENT, "category": "edx_sga", "display_name": "保留的作业"})
    children.append({"id": COURSE_SATISFACTION, "category": "course_satisfaction",
                     "display_name": "课程满意度调查"})
    studio.blocks[COURSE_SATISFACTION] = {
        "id": COURSE_SATISFACTION, "metadata": {"display_name": "课程满意度调查"},
    }
    original_quiz = studio.get_block(PROBLEM)
    original_teaching = [child["id"] for child in studio.find(UNIT)["child_info"]["children"]]

    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=post_quiz_plan, work_root=tmp_path)

    final_children = [child["id"] for child in studio.find(TRAINING)["child_info"]["children"]]
    assert result["status"] == "complete"
    assert final_children == [PRE_QUIZ_DISCUSSION, PROBLEM, POST_QUIZ_ASSIGNMENT, studio.created[0]]
    assert studio.deleted == [EARLIER_POST_QUIZ_DISCUSSION, EXISTING_POLL, POST_QUIZ_DISCUSSION,
                              COURSE_SATISFACTION]
    assert studio.deleted_categories == ["discussion", "poll", "discussion", "course_satisfaction"]
    assert original_quiz == studio.get_block(PROBLEM)
    assert [child["id"] for child in studio.find(UNIT)["child_info"]["children"]] == original_teaching
    assert result["components"][0]["replaced_interactions"] == [
        EARLIER_POST_QUIZ_DISCUSSION, EXISTING_POLL, POST_QUIZ_DISCUSSION, COURSE_SATISFACTION,
    ]
    assert studio.published[TRAINING] == {"published": True, "has_changes": False}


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


def test_run_course_replaces_existing_non_discussion_post_quiz_interaction(tmp_path):
    studio = PostQuizStudio()
    children = studio.find(TRAINING)["child_info"]["children"]
    children[:] = [child for child in children if child["id"] in {PRE_QUIZ_DISCUSSION, PROBLEM, EXISTING_POLL}]
    studio.blocks.pop(EARLIER_POST_QUIZ_DISCUSSION, None)
    studio.blocks.pop(POST_QUIZ_DISCUSSION, None)
    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=post_quiz_plan, work_root=tmp_path)

    assert result["status"] == "complete"
    assert [child["id"] for child in studio.find(TRAINING)["child_info"]["children"]] == [
        PRE_QUIZ_DISCUSSION, PROBLEM, studio.created[0],
    ]
    assert len(studio.created) == 1
    assert studio.deleted == [EXISTING_POLL]
    assert studio.published[TRAINING] == {"published": True, "has_changes": False}


def test_run_course_replaces_post_quiz_satisfaction_survey(tmp_path):
    studio = PostQuizStudio()
    children = studio.find(TRAINING)["child_info"]["children"]
    children[:] = [child for child in children if child["id"] in {PRE_QUIZ_DISCUSSION, PROBLEM}]
    children.append({"id": COURSE_SATISFACTION, "category": "course_satisfaction",
                     "display_name": "课程满意度调查"})
    studio.blocks[COURSE_SATISFACTION] = {
        "id": COURSE_SATISFACTION, "metadata": {"display_name": "课程满意度调查"},
    }
    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=post_quiz_plan, work_root=tmp_path)

    assert result["status"] == "complete"
    assert [child["id"] for child in studio.find(TRAINING)["child_info"]["children"]] == [
        PRE_QUIZ_DISCUSSION, PROBLEM, studio.created[0],
    ]
    assert studio.deleted == [COURSE_SATISFACTION]
    assert studio.deleted_categories == ["course_satisfaction"]
    assert studio.published[TRAINING] == {"published": True, "has_changes": False}


def test_aggregate_failure_status_is_reported_without_touching_that_section(tmp_path):
    studio = PostQuizStudio()

    result = run_course(
        URL, mcp=FakeMCP(), studio=studio,
        analyze=lambda analysis: aggregate_plan(analysis, "result_unavailable", "chapter_result_missing"),
        work_root=tmp_path,
    )

    assert result["status"] == "partial"
    assert result["components"] == [{
        "section": SECTION,
        "status": "failed",
        "analysis_status": "result_unavailable",
        "reason": "chapter_result_missing",
        "interaction_ids": [],
        "vertical": TRAINING,
    }]
    assert studio.created == []
    assert studio.deleted == []
    assert studio.published == {}


def test_failed_new_interaction_does_not_publish_a_partially_replaced_section(tmp_path):
    class RejectsConfiguration(PostQuizStudio):
        def configure_poll(self, parent, locator, fields):
            raise WorkflowError("permission", "Studio 拒绝保存新互动。")

    studio = RejectsConfiguration()

    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=post_quiz_plan, work_root=tmp_path)

    assert result["status"] == "partial"
    assert result["components"][0]["status"] == "failed"
    assert result["publications"] == []
    assert studio.deleted == [EARLIER_POST_QUIZ_DISCUSSION, EXISTING_POLL, POST_QUIZ_DISCUSSION]
    assert studio.published == {}


class SerializedPostQuizStudio(PostQuizStudio):
    MUTATIONS = {
        "delete_component", "create_block", "configure_poll", "configure_survey",
        "configure_discussion", "configure_word_cloud", "configure_debate",
        "reorder_children", "publish_vertical", "publish_sequential",
    }
    IO_METHODS = MUTATIONS | {"get_course_structure", "get_course_publication_structure", "get_block"}

    def __init__(self):
        super().__init__()
        self.active_io = 0
        self.max_active_io = 0
        self.io_events = []
        self.analysis_ready = False
        self.lock = threading.Lock()

    def _io(self, name, callback, *args):
        with self.lock:
            self.active_io += 1
            self.max_active_io = max(self.max_active_io, self.active_io)
            self.io_events.append(name)
            if name in self.MUTATIONS:
                assert self.analysis_ready is True
        time.sleep(0.001)
        try:
            return callback(*args)
        finally:
            with self.lock:
                self.active_io -= 1

    def get_course_structure(self, *args):
        return self._io("get_course_structure", super().get_course_structure, *args)

    def get_course_publication_structure(self, *args):
        return self._io("get_course_publication_structure", super().get_course_publication_structure, *args)

    def get_block(self, *args):
        return self._io("get_block", super().get_block, *args)

    def create_block(self, *args):
        return self._io("create_block", super().create_block, *args)

    def delete_component(self, *args):
        return self._io("delete_component", super().delete_component, *args)

    def configure_poll(self, *args):
        return self._io("configure_poll", super().configure_poll, *args)

    def configure_survey(self, *args):
        return self._io("configure_survey", super().configure_survey, *args)

    def configure_discussion(self, *args):
        return self._io("configure_discussion", super().configure_discussion, *args)

    def configure_word_cloud(self, *args):
        return self._io("configure_word_cloud", super().configure_word_cloud, *args)

    def configure_debate(self, *args):
        return self._io("configure_debate", super().configure_debate, *args)

    def reorder_children(self, *args):
        return self._io("reorder_children", super().reorder_children, *args)

    def publish_vertical(self, *args):
        return self._io("publish_vertical", super().publish_vertical, *args)

    def publish_sequential(self, *args):
        return self._io("publish_sequential", super().publish_sequential, *args)


def test_analysis_finishes_before_serial_writes_and_readbacks(tmp_path):
    studio = SerializedPostQuizStudio()
    returned_batches = ["returned", "returned", "returned"]

    def aggregate_after_all_batches(analysis):
        assert returned_batches == ["returned"] * 3
        studio.analysis_ready = True
        return post_quiz_plan(analysis)

    result = run_course(URL, mcp=FakeMCP(), studio=studio,
                        analyze=aggregate_after_all_batches, work_root=tmp_path)

    assert result["status"] == "complete"
    assert studio.max_active_io == 1
    first_write = next(index for index, event in enumerate(studio.io_events)
                       if event in studio.MUTATIONS)
    assert studio.io_events[:first_write]
    assert all(event in studio.IO_METHODS for event in studio.io_events)
    assert studio.io_events[-1] == "get_course_structure"


def test_aggregate_normal_skip_is_reported_as_no_op(tmp_path):
    studio = PostQuizStudio()
    original_children = [child["id"] for child in studio.find(TRAINING)["child_info"]["children"]]

    result = run_course(
        URL, mcp=FakeMCP(), studio=studio,
        analyze=lambda analysis: aggregate_plan(analysis, "not_target"), work_root=tmp_path,
    )

    assert result["status"] == "complete"
    assert result["components"][0]["analysis_status"] == "not_target"
    assert result["components"][0]["no_op"] is True
    assert [child["id"] for child in studio.find(TRAINING)["child_info"]["children"]] == original_children
    assert studio.created == [] and studio.deleted == [] and studio.published == {}


def test_partial_plan_can_skip_a_source_gap_that_its_section_status_names(tmp_path):
    gallery = loc("imagesgallery", "source_gap_gallery")
    studio = FakeStudio()
    studio.find(UNIT)["child_info"]["children"].append(node(gallery, "有声幻灯片"))
    first = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=None, work_root=tmp_path)
    assert first["status"] == "analysis_required"
    snapshot = json.loads((Path(first["work_dir"]) / "analysis-input.json").read_text(encoding="utf-8"))
    plan = aggregate_plan(snapshot, "gallery_missing", "gallery_missing")

    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=lambda _: plan, work_root=tmp_path)

    assert result["status"] == "partial"
    assert result["components"][0]["analysis_status"] == "gallery_missing"
    assert result["components"][0]["status"] == "skipped"
    assert studio.created == [] and studio.deleted == [] and studio.published == {}


def test_partial_plan_cannot_write_through_a_source_gap_without_a_safe_section_status(tmp_path):
    gallery = loc("imagesgallery", "source_gap_gallery")
    studio = FakeStudio()
    studio.find(UNIT)["child_info"]["children"].append(node(gallery, "有声幻灯片"))
    first = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=None, work_root=tmp_path)
    assert first["status"] == "analysis_required"
    snapshot_path = next(tmp_path.rglob("analysis-input.json"))
    snapshot = json.loads(snapshot_path.read_text(encoding="utf-8"))
    plan = post_quiz_plan(snapshot)

    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=lambda _: plan, work_root=tmp_path)

    assert result["status"] == "failed"
    assert result["error"] == "source_mismatch"
    assert studio.created == [] and studio.deleted == [] and studio.published == {}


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
    assert studio.deleted == [EARLIER_POST_QUIZ_DISCUSSION, EXISTING_POLL, POST_QUIZ_DISCUSSION]
    children = [child["id"] for child in studio.find(TRAINING)["child_info"]["children"]]
    assert POST_QUIZ_DISCUSSION not in children
    assert children[-1] == studio.created[0]
    assert second["components"][0]["replaced_interactions"] == [
        EARLIER_POST_QUIZ_DISCUSSION, EXISTING_POLL, POST_QUIZ_DISCUSSION,
    ]
    assert second["publications"][0]["attempts"] == 0


def test_legacy_single_discussion_checkpoint_expands_safely_to_all_old_interactions(tmp_path):
    studio = PostQuizStudio()
    original_children = copy.deepcopy(studio.find(TRAINING)["child_info"]["children"])
    original_blocks = copy.deepcopy(studio.blocks)
    kwargs = dict(mcp=FakeMCP(), studio=studio, analyze=post_quiz_discussion_plan, work_root=tmp_path)
    first = run_course(URL, **kwargs)
    assert first["status"] == "complete"

    work_dir = Path(first["work_dir"])
    actions_path = work_dir / "actions.json"
    actions = json.loads(actions_path.read_text(encoding="utf-8"))
    plan = json.loads((work_dir / "plan.json").read_text(encoding="utf-8"))["analysis"]
    key = "__post_quiz__:" + TRAINING
    current_operation = actions[key]
    deleted_target = next(target for target in current_operation["targets"]
                          if target["locator"] == POST_QUIZ_DISCUSSION)
    created = studio.created[0]
    created_node = copy.deepcopy(studio.find(created))
    studio.find(TRAINING)["child_info"]["children"] = [
        child for child in original_children if child["id"] != POST_QUIZ_DISCUSSION
    ] + [created_node]
    studio.blocks.update(copy.deepcopy(original_blocks))
    studio.blocks.pop(POST_QUIZ_DISCUSSION, None)
    studio.published = {}
    studio.deleted = []

    actions[key] = {
        "status": "complete",
        "signature": _post_quiz_signature(plan["interactions"], POST_QUIZ_DISCUSSION),
        "section": SECTION,
        "vertical": TRAINING,
        "target": POST_QUIZ_DISCUSSION,
        "target_node": copy.deepcopy(deleted_target["target_node"]),
        "target_inventory": copy.deepcopy(deleted_target["target_inventory"]),
        "before_children": copy.deepcopy(current_operation["before_children"]),
        "item_ids": [item["id"] for item in plan["interactions"]],
    }
    actions_path.write_text(json.dumps(actions, ensure_ascii=False), encoding="utf-8")

    resumed = run_course(URL, **kwargs)

    assert resumed["status"] == "complete"
    assert len(studio.created) == 1
    assert studio.deleted == [EARLIER_POST_QUIZ_DISCUSSION, EXISTING_POLL]
    assert [child["id"] for child in studio.find(TRAINING)["child_info"]["children"]] == [
        PRE_QUIZ_DISCUSSION, PROBLEM, created,
    ]
    assert resumed["components"][0]["replaced_interactions"] == [
        EARLIER_POST_QUIZ_DISCUSSION, EXISTING_POLL, POST_QUIZ_DISCUSSION,
    ]


def test_malformed_v2_checkpoint_stops_before_studio_deletion_or_publication(tmp_path):
    studio = PostQuizStudio()
    original_tree = copy.deepcopy(studio.tree)
    original_blocks = copy.deepcopy(studio.blocks)
    kwargs = dict(mcp=FakeMCP(), studio=studio, analyze=post_quiz_discussion_plan, work_root=tmp_path)
    first = run_course(URL, **kwargs)
    assert first["status"] == "complete"

    work_dir = Path(first["work_dir"])
    actions_path = work_dir / "actions.json"
    actions = json.loads(actions_path.read_text(encoding="utf-8"))
    key = "__post_quiz__:" + TRAINING
    operation = actions[key]
    operation["status"] = "ready"
    for target in operation["targets"]:
        target["status"] = "pending"
    operation["targets"].append("malformed-target-record")
    plan = json.loads((work_dir / "plan.json").read_text(encoding="utf-8"))["analysis"]
    for item in plan["interactions"]:
        actions.pop(item["id"], None)
    actions_path.write_text(json.dumps(actions, ensure_ascii=False), encoding="utf-8")

    studio.tree = original_tree
    studio.blocks = original_blocks
    studio.published = {}
    studio.deleted = []
    studio.deleted_categories = []
    created_before = list(studio.created)

    resumed = run_course(URL, **kwargs)

    assert resumed["status"] == "failed"
    assert resumed["error"] == "invalid_checkpoint"
    assert studio.deleted == []
    assert studio.published == {}
    assert studio.created == created_before
    assert [child["id"] for child in studio.find(TRAINING)["child_info"]["children"]][-3:] == [
        EARLIER_POST_QUIZ_DISCUSSION, EXISTING_POLL, POST_QUIZ_DISCUSSION,
    ]
