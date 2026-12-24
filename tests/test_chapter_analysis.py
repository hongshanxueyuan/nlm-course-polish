import hashlib
import json
import sys
from pathlib import Path

from scripts import nlm_course_polish
from scripts.chapter_analysis import aggregate_chapter_results, prepare_chapter_inputs
from scripts.course_polish import _gallery_caption_fingerprint, _interaction_spec, course_identity, run_course
from tests.test_workflow import (
    CHAPTER,
    ROOT as ROOT_ID,
    COURSE,
    FakeStudio,
    SECTION,
    TRAINING,
    UNIT,
    URL,
    loc,
    node,
)


GALLERY_ONE = loc("imagesgallery", "gallery-one")
GALLERY_TWO = loc("imagesgallery", "gallery-two")


class GalleryStudio(FakeStudio):
    def __init__(self):
        super().__init__()
        children = self.find(UNIT)["child_info"]["children"]
        children.insert(1, node(GALLERY_ONE, "Caption page 1"))
        children.insert(2, node(GALLERY_TWO, "Caption page 2"))


class GalleryMCP:
    def get_lms_base(self, tenant):
        return "https://courses.uat.firacademy.com"

    def get_runtime_course_content(self, tenant, course_id):
        assert course_id == COURSE
        return {
            "course_id": COURSE,
            "name": "Course",
            "chapters": [
                {
                    "block_location": CHAPTER,
                    "name": "Chapter",
                    "sections": [
                        {
                            "block_location": SECTION,
                            "name": "Lesson",
                            "verticals": [
                                {
                                    "block_location": UNIT,
                                    "name": "赋能内容",
                                    "blocks": [
                                        {"category": "html", "name": "lecture", "text": "HTML MUST NOT LEAK"},
                                        {"category": "imagesgallery", "text": "CAPTION PAGE 1"},
                                        {"category": "imagesgallery", "text": "CAPTION PAGE 2"},
                                        {"category": "html", "name": "本节要点", "text": "SUMMARY MUST NOT LEAK"},
                                    ],
                                },
                                {"block_location": TRAINING, "name": "在线训战", "blocks": []},
                            ],
                        }
                    ],
                }
            ],
        }


def _preanalysis(snapshot):
    return {
        "source_fingerprint": snapshot["source_fingerprint"],
        "course_analysis": {
            "facts": ["The course teaches evidence-led customer analysis."],
            "inferences": [],
            "audience": {
                "type": "在岗实战型",
                "evidence_kind": "default",
                "basis": "The source does not identify a different experience type; this is the specified default.",
            },
            "chapters": [
                {"chapter": CHAPTER, "goal": "Apply evidence to customer analysis.", "conclusions": []}
            ],
            "sections": [
                {
                    "section": SECTION,
                    "goal": "Use evidence to understand customer needs.",
                    "basis": "The Gallery captions explain evidence-led analysis.",
                    "kind": "body",
                }
            ],
        },
    }


def test_prepare_chapter_inputs_uses_structure_and_gallery_captions_without_writing_course(tmp_path):
    studio = GalleryStudio()
    initial = run_course(URL, mcp=GalleryMCP(), studio=studio, analyze=None, work_root=tmp_path)
    assert initial["status"] == "analysis_required"
    work_dir = Path(initial["work_dir"])
    snapshot = json.loads((work_dir / "analysis-input.json").read_text(encoding="utf-8"))
    (work_dir / "preanalysis.json").write_text(
        json.dumps(_preanalysis(snapshot), ensure_ascii=False), encoding="utf-8"
    )
    (work_dir / "course-diagnostic.md").write_text("Course diagnostic", encoding="utf-8")

    summary = prepare_chapter_inputs(work_dir)
    assert summary["status"] == "ready"
    manifest = json.loads((work_dir / "chapter-jobs.json").read_text(encoding="utf-8"))

    job = manifest["chapters"][0]
    chapter_input = json.loads((work_dir / job["input_file"]).read_text(encoding="utf-8"))
    packet_fingerprint = chapter_input["input_fingerprint"]
    packet_body = {key: value for key, value in chapter_input.items() if key != "input_fingerprint"}
    expected_fingerprint = hashlib.sha256(
        json.dumps(packet_body, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    assert packet_fingerprint == job["input_fingerprint"] == expected_fingerprint
    target = next(section for section in chapter_input["sections"] if section["section"] == SECTION)
    assert target["structural_target"] is True
    assert target["generation_target"] is True
    assert target["training_unit"] == TRAINING
    assert [caption["text"] for caption in target["captions"]] == ["CAPTION PAGE 1", "CAPTION PAGE 2"]
    assert "HTML MUST NOT LEAK" not in json.dumps(chapter_input, ensure_ascii=False)
    assert "SUMMARY MUST NOT LEAK" not in json.dumps(chapter_input, ensure_ascii=False)
    assert len(manifest["batches"]) == 1 and len(manifest["batches"][0]) == 1
    result = _save_chapter_result(work_dir, manifest, job)
    assert result["input_fingerprint"] == chapter_input["input_fingerprint"]
    summary = aggregate_chapter_results(work_dir)
    assert summary["chapters"][0]["status"] == "complete"
    assert not studio.created and not studio.deleted and not studio.published


def test_prepare_chapter_manifest_uses_root_child_order(tmp_path):
    studio = GalleryStudio()
    initial = run_course(URL, mcp=GalleryMCP(), studio=studio, analyze=None, work_root=tmp_path)
    work_dir = Path(initial["work_dir"])
    snapshot_path = work_dir / "analysis-input.json"
    snapshot = json.loads(snapshot_path.read_text(encoding="utf-8"))
    other_chapter = loc("chapter", "other")
    snapshot["studio"][other_chapter] = {
        "id": other_chapter,
        "parent": ROOT_ID,
        "category": "chapter",
        "name": "Other chapter",
        "children": [],
        "children_known": True,
    }
    root_children = snapshot["studio"][ROOT_ID]["children"]
    snapshot["studio"][ROOT_ID]["children"] = [other_chapter, *root_children]
    reordered = {CHAPTER: snapshot["studio"][CHAPTER], other_chapter: snapshot["studio"][other_chapter],
                 ROOT_ID: snapshot["studio"][ROOT_ID]}
    for locator, value in snapshot["studio"].items():
        if locator not in {CHAPTER, other_chapter, ROOT_ID}:
            reordered[locator] = value
    snapshot["studio"] = reordered
    snapshot_path.write_text(json.dumps(snapshot, ensure_ascii=False), encoding="utf-8")
    preanalysis = _preanalysis(snapshot)
    preanalysis["course_analysis"]["chapters"].append(
        {"chapter": other_chapter, "goal": "No additional teaching goal.", "conclusions": []}
    )
    (work_dir / "preanalysis.json").write_text(
        json.dumps(preanalysis, ensure_ascii=False), encoding="utf-8"
    )
    (work_dir / "course-diagnostic.md").write_text("Course diagnostic", encoding="utf-8")

    prepare_chapter_inputs(work_dir)

    manifest = json.loads((work_dir / "chapter-jobs.json").read_text(encoding="utf-8"))
    assert [chapter["chapter"] for chapter in manifest["chapters"]] == [other_chapter, CHAPTER]


def _index_node(locator, parent, name, children):
    category = locator.split("+type@")[1].split("+")[0]
    return {
        "id": locator,
        "parent": parent,
        "category": category,
        "name": name,
        "children": [child["id"] for child in children],
    }


def _make_snapshot(chapter_specs):
    studio_nodes = {}
    runtime_chapters = []
    chapter_analysis = []
    section_analysis = []
    root_id = loc("course", "course")
    chapter_trees = []
    studio_nodes[root_id] = _index_node(root_id, None, "Course", [])

    for chapter_number, chapter_spec in enumerate(chapter_specs):
        chapter_id = loc("chapter", f"chapter-{chapter_number}")
        section_trees = []
        runtime_sections = []
        section_contexts = []
        for section_number, section_spec in enumerate(chapter_spec["sections"]):
            section_slug = f"{chapter_number}-{section_number}"
            section_id = loc("sequential", f"section-{section_slug}")
            unit_trees = []
            runtime_verticals = []
            if section_spec.get("teaching"):
                teaching_id = loc("vertical", f"teaching-{section_slug}")
                lecture_id = loc("html", f"lecture-{section_slug}")
                summary_id = loc("html", f"summary-{section_slug}")
                teaching_children = [node(lecture_id, "讲解"), node(summary_id, "本节要点")]
                teaching_blocks = [
                    {"category": "html", "name": "讲解", "text": f"HTML ONLY {section_slug}"},
                    {"category": "html", "name": "本节要点", "text": f"SUMMARY ONLY {section_slug}"},
                ]
                for gallery_number, caption in enumerate(section_spec.get("gallery") or []):
                    gallery_id = loc("imagesgallery", f"gallery-{section_slug}-{gallery_number}")
                    teaching_children.append(node(gallery_id, f"Gallery {gallery_number}"))
                    teaching_blocks.append({"category": "imagesgallery", "text": caption})
                unit_trees.append(node(teaching_id, "赋能内容", teaching_children))
                runtime_verticals.append({
                    "block_location": teaching_id,
                    "name": "赋能内容",
                    "blocks": teaching_blocks,
                })
            if section_spec.get("training"):
                training_id = loc("vertical", f"training-{section_slug}")
                problem_id = loc("problem", f"problem-{section_slug}")
                unit_trees.append(node(training_id, "在线训战", [node(problem_id, "题目")]))
                runtime_verticals.append({
                    "block_location": training_id,
                    "name": "在线训战",
                    "blocks": [],
                })
            section_trees.append(node(section_id, section_spec["name"], unit_trees))
            runtime_sections.append({
                "block_location": section_id,
                "name": section_spec["name"],
                "verticals": runtime_verticals,
            })
            section_contexts.append({
                "section": section_id,
                "goal": f"Goal for {section_spec['name']}.",
                "basis": f"Basis for {section_spec['name']}.",
                "kind": section_spec["kind"],
            })
        chapter_trees.append(node(chapter_id, chapter_spec["name"], section_trees))
        runtime_chapters.append({
            "block_location": chapter_id,
            "name": chapter_spec["name"],
            "sections": runtime_sections,
        })
        chapter_analysis.append({
            "chapter": chapter_id,
            "goal": f"Goal for {chapter_spec['name']}.",
            "conclusions": [],
        })
        section_analysis.extend(section_contexts)

    studio_nodes[root_id] = _index_node(root_id, None, "Course", chapter_trees)
    for chapter_tree in chapter_trees:
        studio_nodes[chapter_tree["id"]] = _index_node(chapter_tree["id"], root_id, chapter_tree["display_name"], chapter_tree["child_info"]["children"])
        for section_tree in chapter_tree["child_info"]["children"]:
            studio_nodes[section_tree["id"]] = _index_node(section_tree["id"], chapter_tree["id"], section_tree["display_name"], section_tree["child_info"]["children"])
            for unit_tree in section_tree["child_info"]["children"]:
                studio_nodes[unit_tree["id"]] = _index_node(unit_tree["id"], section_tree["id"], unit_tree["display_name"], unit_tree["child_info"]["children"])
                for block_tree in unit_tree["child_info"]["children"]:
                    studio_nodes[block_tree["id"]] = _index_node(block_tree["id"], unit_tree["id"], block_tree["display_name"], [])

    snapshot = {
        "source_fingerprint": "known-course-fingerprint",
        "studio": studio_nodes,
        "runtime": {"course_id": COURSE, "chapters": runtime_chapters},
        "training": [node for node in studio_nodes.values() if node["category"] == "vertical" and node["name"].strip() == "在线训战"],
    }
    preanalysis = {
        "source_fingerprint": snapshot["source_fingerprint"],
        "course_analysis": {
            "facts": ["The course source contains training content."],
            "inferences": [],
            "audience": {"type": "在岗实战型", "evidence_kind": "default", "basis": "Default audience."},
            "chapters": chapter_analysis,
            "sections": section_analysis,
        },
    }
    return snapshot, preanalysis


def test_prepare_chapters_excludes_overviews_special_chapters_and_cross_section_pairs(tmp_path):
    specs = [
        {"name": "训战启程", "sections": [
            {"name": "Start", "kind": "body", "teaching": True, "training": True, "gallery": ["START CAPTION"]},
        ]},
        {"name": "正文课程", "sections": [
            {"name": "导学", "kind": "overview", "teaching": True, "training": True, "gallery": ["OVERVIEW CAPTION"]},
            {"name": "只有赋能", "kind": "body", "teaching": True, "training": False, "gallery": ["ENABLE ONLY CAPTION"]},
            {"name": "只有训战", "kind": "body", "teaching": False, "training": True},
            {"name": "缺少字幕", "kind": "body", "teaching": True, "training": True, "gallery": []},
            {"name": "可生成", "kind": "body", "teaching": True, "training": True, "gallery": ["BODY CAPTION"]},
        ]},
        {"name": "训战总结／训战输出", "sections": [
            {"name": "Summary", "kind": "body", "teaching": True, "training": True, "gallery": ["SUMMARY CAPTION"]},
        ]},
        {"name": "课程满意度调查", "sections": [
            {"name": "Satisfaction", "kind": "body", "teaching": True, "training": True, "gallery": ["SATISFACTION CAPTION"]},
        ]},
        {"name": "仅有导学的章", "sections": [
            {"name": "导学", "kind": "overview", "teaching": True, "training": True, "gallery": ["OVERVIEW ONLY"]},
        ]},
        {"name": "无法判断的章", "sections": [
            {"name": "待确认", "kind": "unknown", "teaching": True, "training": True, "gallery": ["UNCERTAIN ONLY"]},
        ]},
    ]
    snapshot, preanalysis = _make_snapshot(specs)
    work_dir = Path(tmp_path)
    work_dir.mkdir(exist_ok=True)
    (work_dir / "analysis-input.json").write_text(json.dumps(snapshot, ensure_ascii=False), encoding="utf-8")
    (work_dir / "preanalysis.json").write_text(json.dumps(preanalysis, ensure_ascii=False), encoding="utf-8")
    (work_dir / "course-diagnostic.md").write_text("Course diagnostic", encoding="utf-8")

    prepare_chapter_inputs(work_dir)

    manifest = json.loads((work_dir / "chapter-jobs.json").read_text(encoding="utf-8"))
    chapters = {chapter["name"]: chapter for chapter in manifest["chapters"]}
    assert chapters["训战启程"]["status"] == "excluded_special_chapter"
    assert chapters["训战总结／训战输出"]["status"] == "excluded_special_chapter"
    assert chapters["课程满意度调查"]["status"] == "excluded_special_chapter"
    assert chapters["仅有导学的章"]["status"] == "no_generation_target"
    assert chapters["无法判断的章"]["status"] == "unclassified_target"
    body = chapters["正文课程"]
    body_input = json.loads((work_dir / body["input_file"]).read_text(encoding="utf-8"))
    sections = {section["name"]: section for section in body_input["sections"]}
    assert sections["导学"]["structural_target"] is True
    assert sections["导学"]["generation_target"] is False
    assert sections["只有赋能"]["structural_target"] is False
    assert sections["只有训战"]["structural_target"] is False
    assert sections["缺少字幕"]["structural_target"] is True
    assert sections["缺少字幕"]["status"] == "gallery_missing"
    assert sections["缺少字幕"]["captions"] == []
    assert "HTML ONLY 1-3" not in json.dumps(body_input, ensure_ascii=False)


def test_chapter_job_batches_cap_parallel_work_and_isolate_each_packet(tmp_path):
    specs = [
        {"name": f"Chapter {number}", "sections": [
            {"name": f"Lesson {number}", "kind": "body", "teaching": True, "training": True,
             "gallery": [f"CAPTION FOR CHAPTER {number}"]},
        ]}
        for number in range(5)
    ]
    snapshot, preanalysis = _make_snapshot(specs)
    work_dir = Path(tmp_path)
    work_dir.mkdir(exist_ok=True)
    (work_dir / "analysis-input.json").write_text(json.dumps(snapshot, ensure_ascii=False), encoding="utf-8")
    (work_dir / "preanalysis.json").write_text(json.dumps(preanalysis, ensure_ascii=False), encoding="utf-8")
    (work_dir / "course-diagnostic.md").write_text("Course diagnostic", encoding="utf-8")

    summary = prepare_chapter_inputs(work_dir)

    manifest = json.loads((work_dir / "chapter-jobs.json").read_text(encoding="utf-8"))
    assert summary["scheduled_count"] == 5
    assert manifest["max_concurrency"] == 3
    assert [len(batch) for batch in manifest["batches"]] == [3, 2]
    jobs = {chapter["chapter"]: chapter for chapter in manifest["chapters"]}
    assert [chapter_id for batch in manifest["batches"] for chapter_id in batch] == list(jobs)
    assert len({jobs[chapter_id]["input_file"] for chapter_id in jobs}) == 5
    assert len({jobs[chapter_id]["result_file"] for chapter_id in jobs}) == 5

    for chapter_id, job in jobs.items():
        chapter_input = json.loads((work_dir / job["input_file"]).read_text(encoding="utf-8"))
        encoded = json.dumps(chapter_input, ensure_ascii=False)
        own_number = job["name"].split()[-1]
        assert chapter_input["chapter"]["locator"] == chapter_id
        assert f"CAPTION FOR CHAPTER {own_number}" in encoded
        for other_number in range(5):
            if str(other_number) != own_number:
                assert f"CAPTION FOR CHAPTER {other_number}" not in encoded


def _save_chapter_result(work_dir, manifest, job, *, source_fingerprint=None,
                         result_status="complete", reason=None, interactions_by_section=None):
    chapter_input = json.loads((work_dir / job["input_file"]).read_text(encoding="utf-8"))
    if interactions_by_section is None:
        target = next(section for section in chapter_input["sections"] if section["generation_target"])
        interaction = {
            "id": f"{job['chapter'].rsplit('block@', 1)[-1]}-discussion",
            "section": target["section"],
            "vertical": target["training_unit"],
            "type": "discussion",
            "title": "【讨论广场】一个工作场景",
            "question": "本节介绍了证据核对方法。说说你会如何应用，并回应一位同学。",
            "basis": "The Gallery caption explains evidence checks.",
        }
        interactions_by_section = {target["section"]: [interaction]}
    sections = []
    interactions = []
    for section in chapter_input["sections"]:
        if section["generation_target"] and result_status == "failed":
            sections.append({"section": section["section"], "status": "failed",
                             "interaction_ids": [], "reason": reason or "Chapter analysis failed."})
        elif section["generation_target"]:
            section_interactions = interactions_by_section.get(section["section"], [])
            if len(section_interactions) == 1:
                sections.append({"section": section["section"], "status": "designed",
                                 "interaction_ids": [section_interactions[0]["id"]]})
                interactions.extend(section_interactions)
            else:
                sections.append({"section": section["section"], "status": "failed",
                                 "interaction_ids": [], "reason": "Chapter target was not designed."})
        elif section["structural_target"]:
            sections.append({"section": section["section"], "status": "skipped",
                             "interaction_ids": [], "reason": section["status"]})
        else:
            sections.append({"section": section["section"], "status": "not_target",
                             "interaction_ids": [], "reason": section["status"]})
    result = {
        "chapter": job["chapter"],
        "source_fingerprint": source_fingerprint or manifest["source_fingerprint"],
        "input_fingerprint": job["input_fingerprint"],
        "status": result_status,
        "sections": sections,
        "interactions": [] if result_status == "failed" else interactions,
    }
    if reason:
        result["reason"] = reason
    result_path = work_dir / job["result_file"]
    result_path.parent.mkdir(parents=True, exist_ok=True)
    result_path.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    (work_dir / job["report_file"]).write_text("Chapter plan", encoding="utf-8")
    return result


def test_aggregate_keeps_a_partial_plan_for_valid_chapters_and_excludes_stale_outputs(tmp_path):
    specs = [
        {"name": "Chapter 0", "sections": [
            {"name": "Lesson 0", "kind": "body", "teaching": True, "training": True,
             "gallery": ["CAPTION FOR CHAPTER 0"]},
        ]},
        {"name": "Chapter 1", "sections": [
            {"name": "Lesson 1", "kind": "body", "teaching": True, "training": True,
             "gallery": ["CAPTION FOR CHAPTER 1"]},
        ]},
    ]
    snapshot, preanalysis = _make_snapshot(specs)
    preanalysis["course_analysis"]["sections"][0]["importance"] = "重点"
    work_dir = Path(tmp_path)
    work_dir.mkdir(exist_ok=True)
    (work_dir / "analysis-input.json").write_text(json.dumps(snapshot, ensure_ascii=False), encoding="utf-8")
    (work_dir / "preanalysis.json").write_text(json.dumps(preanalysis, ensure_ascii=False), encoding="utf-8")
    (work_dir / "course-diagnostic.md").write_text("Course diagnostic", encoding="utf-8")
    prepare_chapter_inputs(work_dir)
    manifest = json.loads((work_dir / "chapter-jobs.json").read_text(encoding="utf-8"))
    jobs = [chapter for chapter in manifest["chapters"] if chapter["status"] == "scheduled"]
    assert len(jobs) == 2
    chapter_results = [_save_chapter_result(work_dir, manifest, job) for job in jobs]

    summary = aggregate_chapter_results(work_dir)

    assert summary["status"] == "complete"
    assert summary["artifact_owner"] == "course-polish-coordinator"
    assert summary["source_fingerprint"] == snapshot["source_fingerprint"]
    assert summary["chapters"][0]["chapter"] == jobs[0]["chapter"]
    plan = json.loads((work_dir / summary["plan_file"]).read_text(encoding="utf-8"))
    assert plan["artifact_owner"] == "course-polish-coordinator"
    assert plan["source_fingerprint"] == snapshot["source_fingerprint"]
    assert plan["caption_fingerprint"] == _gallery_caption_fingerprint(snapshot["runtime"])
    assert plan["course_analysis"]["sections"][0]["importance"] == "重点"
    assert plan["course_analysis"]["sections"][0]["kind"] == "body"
    assert [item["section"] for item in plan["interactions"]] == [
        result["interactions"][0]["section"] for result in chapter_results
    ]
    assert "Course diagnostic" in (work_dir / summary["report_file"]).read_text(encoding="utf-8")
    assert "Chapter plan" in (work_dir / summary["report_file"]).read_text(encoding="utf-8")

    _save_chapter_result(work_dir, manifest, jobs[1], source_fingerprint="stale-source")
    stale_summary = aggregate_chapter_results(work_dir)

    assert stale_summary["status"] == "partial"
    assert stale_summary["chapters"][0]["status"] == "complete"
    assert stale_summary["chapters"][1]["status"] == "stale"
    partial_plan = json.loads((work_dir / stale_summary["plan_file"]).read_text(encoding="utf-8"))
    assert partial_plan["analysis_status"] == "partial"
    assert [item["section"] for item in partial_plan["interactions"]] == [chapter_results[0]["interactions"][0]["section"]]
    assert stale_summary["chapters"][1]["sections"][0]["status"] == "result_unavailable"

    _save_chapter_result(work_dir, manifest, jobs[0], source_fingerprint="stale-source")
    stale_only_summary = aggregate_chapter_results(work_dir)

    assert stale_only_summary["status"] == "partial"
    assert stale_only_summary["plan_file"] is None
    assert not (work_dir / "proposed-plan.json").exists()


def test_current_interaction_formats_survive_sequential_design_and_local_validation(tmp_path):
    specs = [{
        "name": "正文课程",
        "sections": [
            {"name": f"第 {number} 节", "kind": "body", "teaching": True, "training": True,
             "gallery": [f"第 {number} 节字幕"]}
            for number in range(1, 6)
        ],
    }]
    snapshot, preanalysis = _make_snapshot(specs)
    identity = course_identity(URL)
    snapshot["identity"] = identity
    (tmp_path / "analysis-input.json").write_text(json.dumps(snapshot, ensure_ascii=False), encoding="utf-8")
    (tmp_path / "preanalysis.json").write_text(json.dumps(preanalysis, ensure_ascii=False), encoding="utf-8")
    (tmp_path / "course-diagnostic.md").write_text("课程诊断", encoding="utf-8")
    prepare_chapter_inputs(tmp_path)
    manifest = json.loads((tmp_path / "chapter-jobs.json").read_text(encoding="utf-8"))
    job = manifest["chapters"][0]
    chapter = json.loads((tmp_path / job["input_file"]).read_text(encoding="utf-8"))
    variants = [
        {"type": "survey", "title": "【小调查】需求变化时，你通常怎样确认？",
         "prompt": "请评分：1 分代表很少，5 分代表总是。", "questions": ["确认需求变化的原因", "确认交付时间"],
         "answers": ["1", "2", "3", "4", "5"]},
        {"type": "voting", "title": "【投一投】", "question": "需求变化时，你会先确认什么？（单选）",
         "answers": ["变化原因", "交付时间"], "min_selections": 1, "max_selections": 1},
        {"type": "discussion", "title": "【讨论广场】", "question": "需求突然变化时，你会先问哪一个问题？"},
        {"type": "word_cloud", "title": "【小调查】",
         "instructions": "需求变化时，最常见的阻碍是什么？例如：时间、信息。请写 1 个词。", "num_inputs": 1},
        {"type": "debate", "title": "【辩一辩】", "scenario": "需求临时发生变化，团队如何安排？",
         "boundary": "在已确认的约束内讨论。", "positive_title": "先回应",
         "positive_description": "尽快沟通并给出反馈。", "negative_title": "先评估",
         "negative_description": "先确认变化的影响。"},
    ]
    interactions_by_section = {}
    for section, fields in zip(chapter["sections"], variants, strict=True):
        interaction = {
            "id": f"interaction:{job['chapter']}:{section['section']}",
            "section": section["section"],
            "vertical": section["training_unit"],
            "basis": "本节字幕中的需求变化场景。",
            **fields,
        }
        interactions_by_section[section["section"]] = [interaction]
    _save_chapter_result(tmp_path, manifest, job, interactions_by_section=interactions_by_section)

    summary = aggregate_chapter_results(tmp_path)
    assert summary["status"] == "complete"
    plan = json.loads((tmp_path / summary["plan_file"]).read_text(encoding="utf-8"))
    interactions = nlm_course_polish._validate_local_plan(tmp_path, identity, plan)
    assert [item["type"] for item in interactions] == [item["type"] for item in variants]
    fields = {item["type"]: _interaction_spec(item)[1] for item in interactions}
    assert fields["survey"]["display_name"] == f'{variants[0]["title"]}：{variants[0]["prompt"]}'
    assert fields["voting"]["display_name"] == "【投一投】"
    assert fields["discussion"]["values"]["display_name"] == f'【讨论广场】：{variants[2]["question"]}'
    assert fields["word_cloud"]["display_name"] == "【小调查】"
    assert fields["debate"]["display_name"] == "【辩一辩】"


def test_read_only_collection_reports_empty_gallery_captions_without_html_fallback(tmp_path):
    class EmptyGalleryMCP(GalleryMCP):
        def get_runtime_course_content(self, tenant, course_id):
            data = super().get_runtime_course_content(tenant, course_id)
            for vertical in data["chapters"][0]["sections"][0]["verticals"]:
                if vertical["name"] == "赋能内容":
                    for block in vertical["blocks"]:
                        if block.get("category") == "imagesgallery":
                            block["text"] = "   "
            return data

    studio = GalleryStudio()
    initial = run_course(URL, mcp=EmptyGalleryMCP(), studio=studio, analyze=None, work_root=tmp_path)
    assert initial["status"] == "analysis_required"
    work_dir = Path(initial["work_dir"])
    snapshot = json.loads((work_dir / "analysis-input.json").read_text(encoding="utf-8"))
    (work_dir / "preanalysis.json").write_text(
        json.dumps(_preanalysis(snapshot), ensure_ascii=False), encoding="utf-8"
    )
    (work_dir / "course-diagnostic.md").write_text("Course diagnostic", encoding="utf-8")

    summary = prepare_chapter_inputs(work_dir)

    manifest = json.loads((work_dir / "chapter-jobs.json").read_text(encoding="utf-8"))
    section = manifest["chapters"][0]["sections"][0]
    assert summary["scheduled_count"] == 0
    assert manifest["chapters"][0]["status"] == "target_source_unavailable"
    assert section["structural_target"] is True
    assert section["generation_target"] is False
    assert section["status"] == "gallery_caption_empty_or_unreadable"
    assert not studio.created and not studio.deleted and not studio.published


def test_aggregate_keeps_valid_interactions_from_a_partial_chapter_result(tmp_path):
    specs = [
        {"name": "Chapter 0", "sections": [
            {"name": "Lesson 0", "kind": "body", "teaching": True, "training": True,
             "gallery": ["CAPTION FOR CHAPTER 0"]},
        ]},
        {"name": "Chapter 1", "sections": [
            {"name": "Lesson 1", "kind": "body", "teaching": True, "training": True,
             "gallery": ["CAPTION FOR CHAPTER 1"]},
        ]},
    ]
    snapshot, preanalysis = _make_snapshot(specs)
    work_dir = Path(tmp_path)
    work_dir.mkdir(exist_ok=True)
    (work_dir / "analysis-input.json").write_text(json.dumps(snapshot, ensure_ascii=False), encoding="utf-8")
    (work_dir / "preanalysis.json").write_text(json.dumps(preanalysis, ensure_ascii=False), encoding="utf-8")
    (work_dir / "course-diagnostic.md").write_text("Course diagnostic", encoding="utf-8")
    prepare_chapter_inputs(work_dir)
    manifest = json.loads((work_dir / "chapter-jobs.json").read_text(encoding="utf-8"))
    jobs = [chapter for chapter in manifest["chapters"] if chapter["status"] == "scheduled"]
    _save_chapter_result(work_dir, manifest, jobs[0])
    _save_chapter_result(work_dir, manifest, jobs[1], result_status="partial",
                         reason="One section needs follow-up.")

    summary = aggregate_chapter_results(work_dir)

    assert summary["status"] == "partial"
    assert summary["chapters"][1]["status"] == "partial"
    plan = json.loads((work_dir / summary["plan_file"]).read_text(encoding="utf-8"))
    assert plan["analysis_status"] == "partial"
    assert len(plan["interactions"]) == 2


def test_partial_chapter_with_interactions_requires_one_discussion(tmp_path):
    specs = [{"name": "Chapter 0", "sections": [
        {"name": "Lesson 0", "kind": "body", "teaching": True, "training": True,
         "gallery": ["CAPTION FOR CHAPTER 0"]},
    ]}]
    snapshot, preanalysis = _make_snapshot(specs)
    work_dir = Path(tmp_path)
    work_dir.mkdir(exist_ok=True)
    (work_dir / "analysis-input.json").write_text(json.dumps(snapshot, ensure_ascii=False), encoding="utf-8")
    (work_dir / "preanalysis.json").write_text(json.dumps(preanalysis, ensure_ascii=False), encoding="utf-8")
    (work_dir / "course-diagnostic.md").write_text("Course diagnostic", encoding="utf-8")
    prepare_chapter_inputs(work_dir)
    manifest = json.loads((work_dir / "chapter-jobs.json").read_text(encoding="utf-8"))
    job = next(chapter for chapter in manifest["chapters"] if chapter["status"] == "scheduled")
    result = _save_chapter_result(work_dir, manifest, job, result_status="partial",
                                  reason="One target needs follow-up.")
    result["interactions"][0].update({
        "type": "voting",
        "title": "【投一投】下一步选择",
        "question": "根据本节方法，你会先检查哪项？",
        "answers": ["核对来源：先确认材料出处", "检查假设：先找出待验证判断"],
        "min_selections": 1,
        "max_selections": 1,
    })
    (work_dir / job["result_file"]).write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")

    summary = aggregate_chapter_results(work_dir)

    assert summary["status"] == "partial"
    assert summary["chapters"][0]["status"] == "invalid"
    assert summary["chapters"][0]["reason"] == "partial_chapter_failed_quantity_check"
    assert summary["plan_file"] is None
    assert not (work_dir / "proposed-plan.json").exists()


def test_aggregate_distinguishes_duplicate_failed_and_valid_chapter_results(tmp_path):
    specs = [
        {"name": f"Chapter {number}", "sections": [
            {"name": f"Lesson {number}", "kind": "body", "teaching": True, "training": True,
             "gallery": [f"CAPTION FOR CHAPTER {number}"]},
        ]}
        for number in range(5)
    ]
    snapshot, preanalysis = _make_snapshot(specs)
    work_dir = Path(tmp_path)
    work_dir.mkdir(exist_ok=True)
    (work_dir / "analysis-input.json").write_text(json.dumps(snapshot, ensure_ascii=False), encoding="utf-8")
    (work_dir / "preanalysis.json").write_text(json.dumps(preanalysis, ensure_ascii=False), encoding="utf-8")
    (work_dir / "course-diagnostic.md").write_text("Course diagnostic", encoding="utf-8")
    prepare_chapter_inputs(work_dir)
    manifest = json.loads((work_dir / "chapter-jobs.json").read_text(encoding="utf-8"))
    jobs = [chapter for chapter in manifest["chapters"] if chapter["status"] == "scheduled"]
    first = _save_chapter_result(work_dir, manifest, jobs[0])
    second = _save_chapter_result(work_dir, manifest, jobs[1])
    _save_chapter_result(work_dir, manifest, jobs[2])
    _save_chapter_result(work_dir, manifest, jobs[3], result_status="failed",
                         reason="Chapter agent could not finish.")
    duplicate_id = first["interactions"][0]["id"]
    second_path = work_dir / jobs[1]["result_file"]
    second["interactions"][0]["id"] = duplicate_id
    second["sections"][0]["interaction_ids"] = [duplicate_id]
    second_path.write_text(json.dumps(second, ensure_ascii=False), encoding="utf-8")

    summary = aggregate_chapter_results(work_dir)

    assert summary["status"] == "partial"
    assert [chapter["status"] for chapter in summary["chapters"]] == [
        "duplicate_interaction_id", "duplicate_interaction_id", "complete", "failed", "missing"
    ]
    assert summary["failed_chapter_count"] == 4
    plan = json.loads((work_dir / summary["plan_file"]).read_text(encoding="utf-8"))
    assert len(plan["interactions"]) == 1
    assert plan["interactions"][0]["section"] == json.loads(
        (work_dir / jobs[2]["input_file"]).read_text(encoding="utf-8")
    )["sections"][0]["section"]
    assert summary["chapters"][3]["sections"][0]["status"] == "failed"
    assert summary["chapters"][4]["sections"][0]["status"] == "result_unavailable"


def _discussion(target, interaction_id):
    return {
        "id": interaction_id,
        "section": target["section"],
        "vertical": target["training_unit"],
        "type": "discussion",
        "title": "【讨论广场】一个工作场景",
        "question": "本节介绍了证据核对方法。说说你会如何应用，并回应一位同学。",
        "basis": "The Gallery caption explains evidence checks.",
    }


def _voting(target, interaction_id):
    return {
        "id": interaction_id,
        "section": target["section"],
        "vertical": target["training_unit"],
        "type": "voting",
        "title": "【投一投】下一步选择",
        "question": "根据本节方法，你会先检查哪项？",
        "answers": ["核对来源：先确认材料出处", "检查假设：先找出待验证判断"],
        "min_selections": 1,
        "max_selections": 1,
        "basis": "The Gallery caption explains evidence checks.",
    }


def test_aggregate_preserves_non_duplicate_sections_when_chapter_id_is_duplicated(tmp_path):
    specs = [
        {"name": "Chapter 0", "sections": [
            {"name": "Lesson 0", "kind": "body", "teaching": True, "training": True,
             "gallery": ["CAPTION FOR CHAPTER 0 LESSON 0"]},
            {"name": "Lesson 1", "kind": "body", "teaching": True, "training": True,
             "gallery": ["CAPTION FOR CHAPTER 0 LESSON 1"]},
        ]},
        {"name": "Chapter 1", "sections": [
            {"name": "Lesson 2", "kind": "body", "teaching": True, "training": True,
             "gallery": ["CAPTION FOR CHAPTER 1"]},
        ]},
        {"name": "Chapter 2", "sections": [
            {"name": "Lesson 3", "kind": "body", "teaching": True, "training": True,
             "gallery": ["CAPTION FOR CHAPTER 2"]},
        ]},
    ]
    snapshot, preanalysis = _make_snapshot(specs)
    work_dir = Path(tmp_path)
    work_dir.mkdir(exist_ok=True)
    (work_dir / "analysis-input.json").write_text(json.dumps(snapshot, ensure_ascii=False), encoding="utf-8")
    (work_dir / "preanalysis.json").write_text(json.dumps(preanalysis, ensure_ascii=False), encoding="utf-8")
    (work_dir / "course-diagnostic.md").write_text("Course diagnostic", encoding="utf-8")
    prepare_chapter_inputs(work_dir)
    manifest = json.loads((work_dir / "chapter-jobs.json").read_text(encoding="utf-8"))
    jobs = [chapter for chapter in manifest["chapters"] if chapter["status"] == "scheduled"]
    inputs = [json.loads((work_dir / job["input_file"]).read_text(encoding="utf-8")) for job in jobs]
    first_targets = [section for section in inputs[0]["sections"] if section["generation_target"]]
    second_target = next(section for section in inputs[1]["sections"] if section["generation_target"])
    third_target = next(section for section in inputs[2]["sections"] if section["generation_target"])
    shared_id = "cross-chapter-duplicate"
    _save_chapter_result(work_dir, manifest, jobs[0], interactions_by_section={
        first_targets[0]["section"]: [_voting(first_targets[0], shared_id)],
        first_targets[1]["section"]: [_discussion(first_targets[1], "chapter-0-discussion")],
    })
    _save_chapter_result(work_dir, manifest, jobs[1], interactions_by_section={
        second_target["section"]: [_discussion(second_target, shared_id)],
    })
    _save_chapter_result(work_dir, manifest, jobs[2], interactions_by_section={
        third_target["section"]: [_discussion(third_target, "chapter-2-discussion")],
    })

    summary = aggregate_chapter_results(work_dir)

    assert summary["status"] == "partial"
    assert summary["chapters"][0]["status"] == "duplicate_interaction_id"
    assert summary["chapters"][0]["sections"][0]["status"] == "duplicate_interaction_id"
    assert summary["chapters"][0]["sections"][0]["interaction_ids"] == []
    assert summary["chapters"][0]["sections"][1]["status"] == "designed"
    assert summary["chapters"][1]["sections"][0]["status"] == "duplicate_interaction_id"
    plan = json.loads((work_dir / summary["plan_file"]).read_text(encoding="utf-8"))
    assert [item["id"] for item in plan["interactions"]] == [
        "chapter-0-discussion", "chapter-2-discussion",
    ]


def test_duplicate_discussion_drops_other_sections_when_quota_cannot_be_confirmed(tmp_path):
    specs = [
        {"name": "Chapter 0", "sections": [
            {"name": "Lesson 0", "kind": "body", "teaching": True, "training": True,
             "gallery": ["CAPTION FOR CHAPTER 0 LESSON 0"]},
            {"name": "Lesson 1", "kind": "body", "teaching": True, "training": True,
             "gallery": ["CAPTION FOR CHAPTER 0 LESSON 1"]},
        ]},
        {"name": "Chapter 1", "sections": [
            {"name": "Lesson 2", "kind": "body", "teaching": True, "training": True,
             "gallery": ["CAPTION FOR CHAPTER 1"]},
        ]},
        {"name": "Chapter 2", "sections": [
            {"name": "Lesson 3", "kind": "body", "teaching": True, "training": True,
             "gallery": ["CAPTION FOR CHAPTER 2"]},
        ]},
    ]
    snapshot, preanalysis = _make_snapshot(specs)
    work_dir = Path(tmp_path)
    work_dir.mkdir(exist_ok=True)
    (work_dir / "analysis-input.json").write_text(json.dumps(snapshot, ensure_ascii=False), encoding="utf-8")
    (work_dir / "preanalysis.json").write_text(json.dumps(preanalysis, ensure_ascii=False), encoding="utf-8")
    (work_dir / "course-diagnostic.md").write_text("Course diagnostic", encoding="utf-8")
    prepare_chapter_inputs(work_dir)
    manifest = json.loads((work_dir / "chapter-jobs.json").read_text(encoding="utf-8"))
    jobs = [chapter for chapter in manifest["chapters"] if chapter["status"] == "scheduled"]
    inputs = [json.loads((work_dir / job["input_file"]).read_text(encoding="utf-8")) for job in jobs]
    first_targets = [section for section in inputs[0]["sections"] if section["generation_target"]]
    second_target = next(section for section in inputs[1]["sections"] if section["generation_target"])
    third_target = next(section for section in inputs[2]["sections"] if section["generation_target"])
    shared_id = "duplicate-required-discussion"
    _save_chapter_result(work_dir, manifest, jobs[0], interactions_by_section={
        first_targets[0]["section"]: [_discussion(first_targets[0], shared_id)],
        first_targets[1]["section"]: [_voting(first_targets[1], "chapter-0-voting")],
    })
    _save_chapter_result(work_dir, manifest, jobs[1], interactions_by_section={
        second_target["section"]: [_discussion(second_target, shared_id)],
    })
    _save_chapter_result(work_dir, manifest, jobs[2], interactions_by_section={
        third_target["section"]: [_discussion(third_target, "chapter-2-discussion")],
    })

    summary = aggregate_chapter_results(work_dir)

    assert summary["status"] == "partial"
    assert summary["chapters"][0]["status"] == "duplicate_interaction_id"
    assert summary["chapters"][0]["sections"][0]["status"] == "duplicate_interaction_id"
    quota_blocked = summary["chapters"][0]["sections"][1]
    assert quota_blocked["status"] == "invalid_plan"
    assert quota_blocked["interaction_ids"] == []
    assert quota_blocked["reason"] == "chapter_discussion_not_confirmed_after_duplicate_interaction_id"
    assert summary["chapters"][1]["sections"][0]["status"] == "duplicate_interaction_id"
    plan = json.loads((work_dir / summary["plan_file"]).read_text(encoding="utf-8"))
    assert [item["id"] for item in plan["interactions"]] == ["chapter-2-discussion"]


def test_offline_prepare_and_aggregate_cli_actions_do_not_open_course_connections(tmp_path, monkeypatch, capsys):
    studio = GalleryStudio()
    initial = run_course(URL, mcp=GalleryMCP(), studio=studio, analyze=None, work_root=tmp_path)
    work_dir = Path(initial["work_dir"])
    snapshot = json.loads((work_dir / "analysis-input.json").read_text(encoding="utf-8"))
    (work_dir / "preanalysis.json").write_text(
        json.dumps(_preanalysis(snapshot), ensure_ascii=False), encoding="utf-8"
    )
    (work_dir / "course-diagnostic.md").write_text("Course diagnostic", encoding="utf-8")

    def no_remote(*args, **kwargs):
        raise AssertionError("offline chapter analysis actions must not connect to Studio or MCP")

    monkeypatch.setattr(nlm_course_polish, "StudioClient", no_remote)
    monkeypatch.setattr(nlm_course_polish, "FileMCP", no_remote)
    monkeypatch.setattr(sys, "argv", ["nlm_course_polish", "prepare-chapters", URL,
                                     "--work-root", str(tmp_path)])
    assert nlm_course_polish.main() == 0
    prepared = json.loads(capsys.readouterr().out)
    manifest = json.loads((work_dir / prepared["jobs_file"]).read_text(encoding="utf-8"))
    job = next(chapter for chapter in manifest["chapters"] if chapter["status"] == "scheduled")
    _save_chapter_result(work_dir, manifest, job)

    monkeypatch.setattr(sys, "argv", ["nlm_course_polish", "aggregate", URL,
                                     "--work-root", str(tmp_path)])
    assert nlm_course_polish.main() == 0
    aggregated_output = capsys.readouterr().out
    aggregated = json.loads(aggregated_output)
    assert aggregated["status"] == "complete"
    assert aggregated["plan_file"] == "proposed-plan.json"
    assert "CAPTION PAGE" not in aggregated_output
    assert not studio.created and not studio.deleted and not studio.published
