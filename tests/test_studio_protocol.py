import copy
import html
import json
from datetime import datetime, timezone
from urllib.parse import unquote, urlsplit

from scripts.course_polish import course_identity, run_course
from scripts.studio import StudioClient
from tests.test_workflow import (
    COURSE, URL, UNIT, FakeMCP, FakeStudio, analysis_plan,
)


class Response:
    def __init__(self, value, status=200):
        self.value = value
        self.status_code = status
        self.text = ""

    def json(self):
        return copy.deepcopy(self.value)


class Cookies:
    def set(self, *args, **kwargs):
        pass

    def __iter__(self):
        return iter(())


class StudioTransport:
    """A mutable HTTP boundary with the field shapes returned by Studio."""

    def __init__(self, studio):
        self.studio = studio
        self.headers = {}
        self.cookies = Cookies()

    def request(self, method, url, **kwargs):
        path = unquote(urlsplit(url).path)
        if path == f"/course/{COURSE}":
            if kwargs.get("params") == {"format": "concise"}:
                return Response(self.studio.get_course_structure(COURSE))
            return Response(self.studio.get_course_publication_structure(COURSE))
        if path == "/xblock/" and method == "POST":
            body = kwargs["json"]
            return Response({"locator": self.studio.create_block(body["parent_locator"], body["category"])})
        if not path.startswith("/xblock/"):
            return Response({}, 404)
        rest = path[len("/xblock/"):]
        if rest.endswith("/handler/studio_submit"):
            locator = rest.removesuffix("/handler/studio_submit")
            body = json.loads(kwargs["data"].decode("utf-8"))
            self.studio.configure_poll(UNIT, locator, body)
            return Response({"result": "success"})
        if rest.endswith("/studio_view"):
            locator = rest.removesuffix("/studio_view")
            fields = self.studio.get_block(locator)["metadata"]
            content = (f'<input name="display_name" id="poll-display-name" value="{html.escape(fields.get("display_name", ""), quote=True)}">'
                       f'<textarea name="question" id="poll-question-editor">{html.escape(fields.get("question", ""))}</textarea>')
            return Response({"html": content, "resources": []})
        if method == "PUT":
            self.studio.reorder_children(rest, kwargs["json"]["children"])
            return Response({"id": rest})
        if method == "POST" and kwargs.get("headers", {}).get("X-HTTP-Method-Override") == "PATCH":
            self.studio.publish_vertical(rest)
            return Response({"id": rest})
        if method == "GET":
            block = self.studio.get_block(rest)
            if "+type@poll+" in rest:
                fields = block["metadata"]
                metadata = {k: fields[k] for k in ("min_selections", "max_selections") if k in fields}
                metadata["answers"] = [[a["key"], {k: v for k, v in a.items() if k != "key"}]
                                       for a in fields.get("answers", [])]
                block = {"id": rest, "category": "poll", "display_name": fields.get("display_name", ""),
                         "data": "", "metadata": metadata}
            return Response(block)
        return Response({}, 404)


def test_course_entry_verifies_actual_studio_poll_read_shape(tmp_path):
    course = FakeStudio()
    transport = StudioTransport(course)
    studio = StudioClient(course_identity(URL), environ={"FIRA_SAAS_OP_COOKIE": "sessionid=test; csrftoken=csrf"},
                          session_factory=lambda: transport)
    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=analysis_plan, work_root=tmp_path,
                        now=lambda: datetime(2026, 11, 27, tzinfo=timezone.utc))
    assert result["status"] == "complete"
    assert len(course.created) == 1
    assert course.blocks[course.created[0]]["metadata"]["max_selections"] == 2
    assert course.published[UNIT]["published"] is True


def test_course_entry_reports_permission_failure_without_exposing_credentials(tmp_path):
    class ForbiddenTransport(StudioTransport):
        def request(self, method, url, **kwargs):
            return Response({}, 403)

    course = FakeStudio()
    studio = StudioClient(course_identity(URL), environ={"FIRA_SAAS_OP_COOKIE": "sessionid=very-secret; csrftoken=csrf-secret"},
                          session_factory=lambda: ForbiddenTransport(course))
    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=analysis_plan, work_root=tmp_path)
    assert result["status"] == "failed"
    assert result["error"] == "permission"
    assert "very-secret" not in str(result) and "csrf-secret" not in str(result)
    assert not course.created and not course.published


def test_course_entry_stops_on_mcp_tenant_mismatch(tmp_path):
    class WrongTenant(FakeMCP):
        def get_lms_base(self, tenant):
            return "https://courses.firacademy.com"

    course = FakeStudio()
    studio = StudioClient(course_identity(URL), environ={"FIRA_SAAS_OP_COOKIE": "sessionid=test; csrftoken=csrf"},
                          session_factory=lambda: StudioTransport(course))
    result = run_course(URL, mcp=WrongTenant(), studio=studio, analyze=analysis_plan, work_root=tmp_path)
    assert result["status"] == "failed"
    assert result["error"] == "tenant_mismatch"
    assert not course.created and not course.published


def test_transient_studio_read_failure_recovers_without_repeating_writes(tmp_path):
    class TransientTransport(StudioTransport):
        def __init__(self, course):
            super().__init__(course)
            self.failed = False

        def request(self, method, url, **kwargs):
            if method == "GET" and "/xblock/" in url and not self.failed:
                self.failed = True
                return Response({}, 502)
            return super().request(method, url, **kwargs)

    course = FakeStudio()
    transport = TransientTransport(course)
    studio = StudioClient(course_identity(URL), environ={"FIRA_SAAS_OP_COOKIE": "sessionid=test; csrftoken=csrf"},
                          session_factory=lambda: transport)
    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=analysis_plan, work_root=tmp_path)
    assert result["status"] == "complete"
    assert len(course.created) == 1
    assert course.published[UNIT]["published"] is True
