from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from .chapter_analysis import aggregate_chapter_results, prepare_chapter_inputs
from .course_polish import (WorkflowError, _aggregate_section_statuses, _course_dir, _json_value,
                            _plan, _validate_plan_source_gaps, course_identity, run_course)
from .studio import StudioClient


class FileMCP:
    """Read the host agent's fresh, course-scoped MCP results."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory

    def _read(self, name: str) -> Any:
        path = self.directory / name
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise WorkflowError("source_unavailable", f"课程 MCP 返回文件 {name} 不可读取。") from exc
        if isinstance(value, dict) and isinstance(value.get("structuredContent"), dict):
            value = value["structuredContent"]
        if isinstance(value, dict) and "result" in value and len(value) == 1:
            value = value["result"]
        return _json_value(value)

    def get_lms_base(self, tenant: str) -> Any:
        return self._read("mcp-lms-base.json")

    def get_runtime_course_content(self, tenant: str, course_id: str) -> Any:
        return self._read("mcp-runtime.json")


def _arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="分析和发布课程互动")
    parser.add_argument("action", choices=("locate", "run", "validate", "prepare-chapters", "aggregate"))
    parser.add_argument("course_url")
    parser.add_argument("--work-root", type=Path, default=Path.cwd())
    parser.add_argument("--plan", type=Path, help="由子 agent 根据 analysis-input.json 生成的方案")
    return parser.parse_args()


def _read_plan(path: Path) -> Any:
    try:
        plan = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise WorkflowError("invalid_plan", "教学方案文件不可读取。") from exc
    if isinstance(plan, dict) and isinstance(plan.get("analysis"), dict) and "interactions" not in plan:
        return plan["analysis"]
    return plan


def _read_snapshot(directory: Path, identity: dict[str, str]) -> dict[str, Any]:
    try:
        analysis = json.loads((directory / "analysis-input.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise WorkflowError("invalid_snapshot", "本地课程快照不可读取。") from exc
    if (not isinstance(analysis, dict) or analysis.get("identity") != identity
            or not isinstance(analysis.get("source_fingerprint"), str)
            or not isinstance(analysis.get("studio"), dict)
            or not isinstance(analysis.get("training"), list)
            or ("source_gaps" in analysis and not isinstance(analysis.get("source_gaps"), list))):
        raise WorkflowError("invalid_snapshot", "本地课程快照与目标课程不一致或不完整。")
    return analysis


def _validate_aggregate_artifact(directory: Path, plan: Any) -> None:
    if not isinstance(plan, dict) or "artifact_owner" not in plan:
        return
    try:
        summary = json.loads((directory / "aggregation.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise WorkflowError("invalid_plan", "整课聚合状态不可读取，不能运行聚合方案。") from exc
    if (not isinstance(summary, dict)
            or summary.get("artifact_owner") != "course-polish-coordinator"
            or summary.get("status") != plan.get("analysis_status")
            or summary.get("source_fingerprint") != plan.get("source_fingerprint")
            or summary.get("plan_file") != "proposed-plan.json"):
        raise WorkflowError("invalid_plan", "聚合摘要与题后互动方案不一致，需要重新汇总并校验。")


def _validate_local_plan(directory: Path, identity: dict[str, str], plan: Any) -> list[dict[str, Any]]:
    analysis = _read_snapshot(directory, identity)
    interactions = _plan(analysis, plan)
    statuses = _aggregate_section_statuses(analysis, plan)
    _validate_plan_source_gaps(analysis, plan, statuses)
    _validate_aggregate_artifact(directory, plan)
    return interactions


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    args = _arguments()
    try:
        identity = course_identity(args.course_url)
        directory = _course_dir(args.work_root, identity)
        if args.action == "locate":
            directory.mkdir(parents=True, exist_ok=True)
            result = {"identity": identity, "work_dir": str(directory),
                      "mcp_files": ["mcp-lms-base.json", "mcp-runtime.json"]}
        elif args.action == "prepare-chapters":
            result = prepare_chapter_inputs(directory)
        elif args.action == "aggregate":
            result = aggregate_chapter_results(directory)
        elif args.action == "validate":
            if not args.plan:
                raise WorkflowError("invalid_plan", "校验方案时必须提供方案文件。")
            try:
                interactions = _validate_local_plan(directory, identity, _read_plan(args.plan))
            except (KeyError, TypeError) as exc:
                raise WorkflowError("invalid_snapshot", "本地课程快照结构无效。") from exc
            result = {"status": "valid", "interaction_count": len(interactions), "work_dir": str(directory)}
        else:
            if args.plan:
                plan = _read_plan(args.plan)
                try:
                    _validate_local_plan(directory, identity, plan)
                except (KeyError, TypeError) as exc:
                    raise WorkflowError("invalid_snapshot", "本地课程快照结构无效。") from exc
                analyze = lambda analysis: plan
            else:
                analyze = None
            studio = StudioClient(identity)
            result = run_course(args.course_url, mcp=FileMCP(directory), studio=studio, analyze=analyze,
                                work_root=args.work_root)
    except WorkflowError as exc:
        result = {"status": "failed", "error": exc.code, "message": exc.message}
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 1 if result.get("status") == "failed" else 0


if __name__ == "__main__":
    raise SystemExit(main())
