import copy
import html
import json
from urllib.parse import unquote, urlsplit

from scripts.course_polish import course_identity, run_course
from scripts.studio import StudioClient
from tests.test_workflow import (
    COURSE, DISCUSSION, LESSON, POST_QUIZ_DISCUSSION, PROBLEM, SECTION, SUMMARY, TRAINING,
    URL, UNIT, FakeMCP, FakeStudio, analysis_plan,
)


class Response:
    def __init__(self, value, status=200, text=None):
        self.value = value
        self.status_code = status
        self.text = value if text is None and isinstance(value, str) else text or ""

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
        self.learner_requests = []
        self.learner_orders = []
        self.publish_requests = []
        self.delete_requests = []
        self.requests = []
        self.fail_course_reads_after_delete = 0

    def request(self, method, url, **kwargs):
        parsed = urlsplit(url)
        path = unquote(parsed.path)
        self.requests.append({
            "method": method,
            "path": path,
            "params": copy.deepcopy(kwargs.get("params")),
            "headers": copy.deepcopy(kwargs.get("headers", {})),
            "json": copy.deepcopy(kwargs.get("json")),
        })
        if (method == "GET" and path == f"/course/{COURSE}"
                and kwargs.get("params") == {"format": "concise"}
                and self.delete_requests and self.fail_course_reads_after_delete):
            self.fail_course_reads_after_delete -= 1
            return Response({}, 502)
        if parsed.netloc.startswith("courses.") and path.startswith("/xblock/") and method == "GET":
            locator = path.removeprefix("/xblock/")
            self.learner_requests.append((parsed.netloc, locator))
            self.learner_orders.append((locator, list(self.studio.rendered_children.get(locator, []))))
            return Response("", text=self.studio.get_learner_block(locator))
        if path == f"/course/{COURSE}":
            if kwargs.get("params") == {"format": "concise"}:
                return Response(self.studio.get_course_structure(COURSE))
            tree = self.studio.get_course_publication_structure(COURSE)

            def omit_vertical_children(item):
                if item["category"] == "vertical":
                    item.pop("child_info", None)
                    item["has_children"] = True
                    return
                for child in item.get("child_info", {}).get("children", []):
                    omit_vertical_children(child)

            omit_vertical_children(tree)
            return Response(tree)
        if path == "/xblock/" and method == "POST":
            body = kwargs["json"]
            return Response({"locator": self.studio.create_block(body["parent_locator"], body["category"])})
        if not path.startswith("/xblock/"):
            return Response({}, 404)
        rest = path[len("/xblock/"):]
        if method == "DELETE":
            self.delete_requests.append(rest)
            referer = kwargs.get("headers", {}).get("Referer", "")
            parent = unquote(referer.rsplit("/", 1)[-1])
            self.studio.delete_discussion(parent, rest)
            return Response({"id": rest})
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
            self.publish_requests.append(rest)
            if "+type@sequential+" in rest:
                self.studio.publish_sequential(rest)
            else:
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
    result = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=analysis_plan, work_root=tmp_path)
    assert result["status"] == "complete"
    assert len(course.created) == 1
    assert course.blocks[course.created[0]]["metadata"]["max_selections"] == 2
    assert course.published[SECTION]["published"] is True
    assert course.published[TRAINING]["published"] is True
    assert transport.delete_requests == [POST_QUIZ_DISCUSSION]
    delete = next(request for request in transport.requests if request["method"] == "DELETE")
    assert delete["path"] == f"/xblock/{POST_QUIZ_DISCUSSION}"
    assert delete["headers"]["X-CSRFToken"] == "csrf"
    assert delete["headers"]["Referer"] == f"{course_identity(URL)['studio_base']}/container/{TRAINING}"
    publication_requests = [request for request in transport.requests
                            if request["headers"].get("X-HTTP-Method-Override") == "PATCH"]
    assert [(request["method"], request["path"], request["json"]) for request in publication_requests] == [
        ("POST", f"/xblock/{SECTION}", {"publish": "make_public"}),
        ("POST", f"/xblock/{TRAINING}", {"publish": "make_public"}),
    ]
    assert all(request["headers"]["X-CSRFToken"] == "csrf" for request in publication_requests)


def test_studio_client_reads_rendered_vertical_through_lms_session():
    course = FakeStudio()
    transport = StudioTransport(course)
    studio = StudioClient(course_identity(URL), environ={"FIRA_SAAS_OP_COOKIE": "sessionid=test; csrftoken=csrf"},
                          session_factory=lambda: transport)

    learner_html = studio.get_learner_block(UNIT)

    assert f'data-usage-id="{UNIT}"' in learner_html
    assert transport.learner_requests == [("courses.uat.firacademy.com", UNIT)]
    assert [learner_html.index(locator) for locator in (LESSON, SUMMARY, DISCUSSION)] == sorted(
        learner_html.index(locator) for locator in (LESSON, SUMMARY, DISCUSSION)
    )


def test_run_course_uses_rendered_order_when_published_outline_omits_vertical_children(tmp_path):
    course = FakeStudio()
    transport = StudioTransport(course)
    studio = StudioClient(course_identity(URL), environ={"FIRA_SAAS_OP_COOKIE": "sessionid=test; csrftoken=csrf"},
                          session_factory=lambda: transport)

    first = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=analysis_plan, work_root=tmp_path)
    first_publish_requests = list(transport.publish_requests)
    second = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=analysis_plan, work_root=tmp_path)

    first_unit = next(item for item in first["publications"] if item.get("section") == SECTION)
    second_unit = next(item for item in second["publications"] if item.get("section") == SECTION)
    assert first_unit["status"] == second_unit["status"] == "complete"
    assert second_unit["attempts"] == 0
    assert first_publish_requests == [SECTION, TRAINING]
    assert transport.publish_requests == first_publish_requests
    assert any(locator == TRAINING for _host, locator in transport.learner_requests)
    assert transport.learner_orders[-1] == (TRAINING, [PROBLEM, course.created[0]])


def test_delete_write_requires_readback_and_recovery_does_not_repeat_delete(tmp_path):
    course = FakeStudio()
    transport = StudioTransport(course)
    transport.fail_course_reads_after_delete = 3
    studio = StudioClient(course_identity(URL), environ={"FIRA_SAAS_OP_COOKIE": "sessionid=test; csrftoken=csrf"},
                          session_factory=lambda: transport)

    first = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=analysis_plan, work_root=tmp_path)

    assert first["status"] == "partial"
    assert first["components"][0]["status"] == "unconfirmed"
    assert first["publications"] == []
    assert course.deleted == [POST_QUIZ_DISCUSSION]
    assert transport.delete_requests == [POST_QUIZ_DISCUSSION]
    assert course.created == []
    assert transport.publish_requests == []

    recovered = run_course(URL, mcp=FakeMCP(), studio=studio, analyze=analysis_plan, work_root=tmp_path)

    assert recovered["status"] == "complete"
    assert len(course.created) == 1
    assert transport.delete_requests == [POST_QUIZ_DISCUSSION]
    assert transport.publish_requests == [SECTION, TRAINING]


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
    assert course.published[TRAINING]["published"] is True
    assert course.published[SECTION]["published"] is True
