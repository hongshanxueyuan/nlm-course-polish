from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from .course_polish import WorkflowError, _course_dir, _json_value, course_identity, run_course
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

    def get_course_structure(self, tenant: str, course_id: str) -> Any:
        return self._read("mcp-structure.json")


def _arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="分析和发布课程互动")
    parser.add_argument("action", choices=("locate", "run"))
    parser.add_argument("course_url")
    parser.add_argument("--work-root", type=Path, default=Path.cwd())
    parser.add_argument("--plan", type=Path, help="由宿主 AI 根据 analysis-input.json 生成的方案")
    parser.add_argument("--decision", choices=("continue", "wait"), help="仅在原题读取异常并获用户选择后传入")
    return parser.parse_args()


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
                      "mcp_files": ["mcp-lms-base.json", "mcp-runtime.json", "mcp-structure.json"]}
        else:
            studio = StudioClient(identity)
            if args.plan:
                try:
                    plan = json.loads(args.plan.read_text(encoding="utf-8"))
                except (OSError, ValueError) as exc:
                    raise WorkflowError("invalid_plan", "教学方案文件不可读取。") from exc
                if isinstance(plan, dict) and isinstance(plan.get("analysis"), dict) and "interactions" not in plan:
                    plan = plan["analysis"]
                analyze = lambda analysis: plan
            else:
                analyze = None
            result = run_course(args.course_url, mcp=FileMCP(directory), studio=studio, analyze=analyze,
                                work_root=args.work_root,
                                decide=(lambda context: args.decision) if args.decision else None)
    except WorkflowError as exc:
        result = {"status": "failed", "error": exc.code, "message": exc.message}
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 1 if result.get("status") == "failed" else 0


if __name__ == "__main__":
    raise SystemExit(main())
