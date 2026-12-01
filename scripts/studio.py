from __future__ import annotations

import json
import os
from html.parser import HTMLParser
from typing import Any, Callable
from urllib.parse import quote, urlsplit

import requests

from .course_polish import BLOCK_RE, COURSE_RE, WorkflowError


class _PollEditor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.names: list[str] = []
        self.questions: list[str] = []
        self.feedbacks: list[str] = []
        self._question: list[str] | None = None
        self._feedback: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        fields = dict(attrs)
        if tag == "input" and fields.get("id") == "poll-display-name":
            self.names.append(fields.get("value") or "")
        if tag == "textarea" and fields.get("id") == "poll-question-editor":
            self._question = []
        if tag == "textarea" and fields.get("id") == "poll-feedback-editor":
            self._feedback = []

    def handle_data(self, data: str) -> None:
        if self._question is not None:
            self._question.append(data)
        if self._feedback is not None:
            self._feedback.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "textarea" and self._question is not None:
            self.questions.append("".join(self._question))
            self._question = None
        if tag == "textarea" and self._feedback is not None:
            self.feedbacks.append("".join(self._feedback))
            self._feedback = None


class _DebateEditor(HTMLParser):
    INPUTS = {"display_name", "positive_title", "negative_title"}
    TEXTAREAS = {"debate_title", "positive_description", "negative_description"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.values: dict[str, list[str]] = {}
        self._key: str | None = None
        self._parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        fields = dict(attrs)
        identifier = fields.get("id") or ""
        if not identifier.startswith("debate_edit_"):
            return
        key = identifier.removeprefix("debate_edit_")
        if tag == "input" and key in self.INPUTS:
            self.values.setdefault(key, []).append(fields.get("value") or "")
        elif tag == "textarea" and key in self.TEXTAREAS:
            self._key, self._parts = key, []

    def handle_data(self, data: str) -> None:
        if self._key is not None:
            self._parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "textarea" and self._key is not None:
            self.values.setdefault(self._key, []).append("".join(self._parts))
            self._key = None


class StudioClient:
    """Narrow Studio reader/writer. Cookie credentials take precedence over account/password."""

    def __init__(self, identity: dict[str, str], *, environ: Any = None,
                 session_factory: Callable[[], Any] = requests.Session) -> None:
        if any(urlsplit(identity.get(key, "")).scheme != "https" for key in ("studio_base", "lms_base")):
            raise WorkflowError("invalid_course", "Studio 和 LMS 连接必须使用 HTTPS。")
        self.identity = identity
        self.environ = os.environ if environ is None else environ
        self.session_factory = session_factory
        self.session: Any = None
        self.csrf = ""
        self._authenticate()

    def _authenticate(self) -> None:
        self.session = self.session_factory()
        self.session.headers.update({"User-Agent": "Mozilla/5.0", "Accept": "application/json, text/plain, */*"})
        host = urlsplit(self.identity["studio_base"]).hostname or ""
        cookie_header = self.environ.get("FIRA_SAAS_OP_COOKIE", "").strip()
        csrf = self.environ.get("FIRA_SAAS_OP_CSRF_TOKEN", "").strip()
        if cookie_header:
            cookies = {}
            for part in cookie_header.split(";"):
                if "=" in part:
                    key, value = part.strip().split("=", 1)
                    if key.strip():
                        cookies[key.strip()] = value.strip()
            for key, value in cookies.items():
                self.session.cookies.set(key, value, domain=host)
            self.csrf = csrf or cookies.get("csrftoken", "")
            if not self.csrf:
                raise WorkflowError("authentication", "Studio Cookie 缺少对应 CSRF token。")
            return
        account = self.environ.get("FIRA_SAAS_OP_ACCOUNT", "").strip()
        password = self.environ.get("FIRA_SAAS_OP_PASSWORD", "").strip()
        if not account or not password:
            raise WorkflowError("authentication", "请配置 Studio 账号密码，或 Cookie 与 CSRF token。")
        response = self._send("POST", self.identity["lms_base"] + "/openapi/v1/auth/login/",
                              data={"account": account, "password": password}, retry_auth=False)
        if response.status_code in {401, 403} or 300 <= response.status_code < 400:
            raise WorkflowError("authentication", "Studio 账号密码登录失败。")
        self._check(response, "登录")
        try:
            payload = response.json()
            jwt = payload.get("meta", {}).get("jwt")
        except (ValueError, AttributeError):
            jwt = None
        if not isinstance(jwt, str) or not jwt:
            raise WorkflowError("authentication", "登录未返回有效的 Studio 会话。")
        self.session.headers["Authorization"] = "Bearer " + jwt
        response = self._send("GET", self.identity["studio_base"] + "/course/" + self.identity["course_id"],
                              headers={"Accept": "text/html,*/*"}, retry_auth=False)
        self._check(response, "建立 Studio 会话")
        self.csrf = csrf
        if not self.csrf:
            for cookie in self.session.cookies:
                domain = str(getattr(cookie, "domain", "")).lstrip(".").lower()
                if cookie.name == "csrftoken" and (host == domain or host.endswith("." + domain)):
                    self.csrf = cookie.value
                    break
        if not self.csrf:
            raise WorkflowError("authentication", "Studio 会话未提供 CSRF token。")

    def _send(self, method: str, url: str, *, retry_auth: bool = True, **kwargs: Any) -> Any:
        for attempt in range(3 if method == "GET" else 1):
            try:
                response = self.session.request(method, url, timeout=60, allow_redirects=False, **kwargs)
            except (requests.Timeout, TimeoutError) as exc:
                if method == "GET" and attempt < 2:
                    continue
                raise WorkflowError("timeout", "Studio 请求超时，写入结果需要回读。") from exc
            except (requests.RequestException, OSError) as exc:
                if method == "GET" and attempt < 2:
                    continue
                raise WorkflowError("network", "Studio 网络连接失败。") from exc
            if method == "GET" and response.status_code in {502, 503, 504} and attempt < 2:
                continue
            break
        if method == "GET" and retry_auth and (response.status_code == 401 or 300 <= response.status_code < 400):
            self._authenticate()
            return self._send(method, url, retry_auth=False, **kwargs)
        return response

    @staticmethod
    def _check(response: Any, stage: str) -> None:
        status = int(response.status_code)
        if 300 <= status < 400 or status == 401:
            raise WorkflowError("authentication", f"Studio {stage}时会话失效或认证失败。")
        if status == 403:
            raise WorkflowError("permission", f"Studio {stage}被拒绝，请检查账号权限或 CSRF。")
        if status >= 400:
            raise WorkflowError("studio_error", f"Studio {stage}返回 HTTP {status}。")

    def _request(self, method: str, path: str, *, parent: str = "", **kwargs: Any) -> Any:
        headers = {"Accept": "application/json, text/plain, */*"}
        if method != "GET":
            headers.update({"X-CSRFToken": self.csrf, "X-Requested-With": "XMLHttpRequest",
                            "Origin": self.identity["studio_base"],
                            "Referer": self.identity["studio_base"] + "/container/" + parent})
        headers.update(kwargs.pop("headers", {}))
        response = self._send(method, self.identity["studio_base"] + path, headers=headers, **kwargs)
        self._check(response, path.split("/")[1] or "请求")
        try:
            return response.json()
        except ValueError as exc:
            raise WorkflowError("studio_error", "Studio 返回的 JSON 无法读取。") from exc

    def _locator(self, value: str, category: str | None = None) -> str:
        match = BLOCK_RE.fullmatch(value or "")
        course = COURSE_RE.fullmatch(self.identity["course_id"])
        if not match or match.groups()[:3] != course.groups() or category and match.group(4) != category:
            raise WorkflowError("invalid_locator", "组件定位不属于目标课程或类型不匹配。")
        return quote(value, safe=":+@._-")

    def get_course_structure(self, course_id: str) -> Any:
        self._course(course_id)
        return self._request("GET", "/course/" + course_id, params={"format": "concise"})

    def get_course_publication_structure(self, course_id: str) -> Any:
        self._course(course_id)
        return self._request("GET", "/course/" + course_id)

    def get_learner_block(self, locator: str) -> str:
        path = self._locator(locator, "vertical")
        response = self._send(
            "GET",
            self.identity["lms_base"] + "/xblock/" + path,
            headers={"Accept": "text/html,application/xhtml+xml"},
        )
        self._check(response, "读取学员版单元")
        body = getattr(response, "text", None)
        if not isinstance(body, str):
            raise WorkflowError("studio_error", "学员版单元返回的数据格式无效。")
        return body

    def get_grading_settings(self, course_id: str) -> Any:
        self._course(course_id)
        return self._request("GET", "/settings/grading/" + course_id)

    def _course(self, course_id: str) -> None:
        if course_id != self.identity["course_id"]:
            raise WorkflowError("invalid_course", "Studio 客户端只能读取目标课程。")

    def get_block(self, locator: str) -> dict[str, Any]:
        path = self._locator(locator)
        block = self._request("GET", "/xblock/" + path)
        if not isinstance(block, dict):
            raise WorkflowError("studio_error", "Studio 组件数据格式无效。")
        if "+type@poll+" in locator or "+type@survey+" in locator:
            editor = self._request("GET", "/xblock/" + path + "/studio_view")
            parser = _PollEditor()
            if isinstance(editor, dict) and isinstance(editor.get("html"), str):
                parser.feed(editor["html"])
            metadata = dict(block.get("metadata") or {})
            if len(parser.names) == 1:
                metadata["display_name"] = parser.names[0]
            if len(parser.questions) == 1:
                metadata["question"] = parser.questions[0]
            if len(parser.feedbacks) == 1:
                metadata["feedback"] = parser.feedbacks[0]
            for key in ("questions", "answers"):
                entries = metadata.get(key)
                if isinstance(entries, list):
                    converted = []
                    for entry in entries:
                        if isinstance(entry, (list, tuple)) and len(entry) == 2 and isinstance(entry[1], dict):
                            converted.append({"key": entry[0], **entry[1]})
                        elif isinstance(entry, (list, tuple)) and len(entry) == 2 and isinstance(entry[1], str):
                            converted.append({"key": entry[0], "label": entry[1]})
                        elif isinstance(entry, dict):
                            converted.append(entry)
                    metadata[key] = converted
            block["metadata"] = metadata
        elif "+type@debate+" in locator:
            editor = self._request("GET", "/xblock/" + path + "/studio_view")
            parser = _DebateEditor()
            if isinstance(editor, dict) and isinstance(editor.get("html"), str):
                parser.feed(editor["html"])
            metadata = dict(block.get("metadata") or {})
            for key, values in parser.values.items():
                if len(values) == 1:
                    metadata[key] = values[0]
            block["metadata"] = metadata
        return block

    def create_block(self, parent: str, category: str) -> str:
        self._locator(parent, "vertical")
        if category not in {"poll", "survey", "discussion", "word_cloud", "debate"}:
            raise WorkflowError("invalid_plan", "互动类型不受支持。")
        body = {"parent_locator": parent, "category": category}
        if category == "discussion":
            body["type"] = "discussion"
        result = self._request("POST", "/xblock/", parent=parent,
                               json=body)
        locator = result.get("locator") if isinstance(result, dict) else None
        self._locator(locator, category)
        return locator

    def create_exam_block(self, parent: str, category: str, display_name: str) -> str:
        parents = {"sequential": "chapter", "vertical": "sequential", "problem": "vertical"}
        if category not in parents:
            raise WorkflowError("invalid_plan", "考试组件类型不受支持。")
        self._locator(parent, parents[category])
        body = {"parent_locator": parent, "category": category, "display_name": display_name}
        if category == "problem":
            body["boilerplate"] = "multiplechoice.yaml"
        result = self._request("POST", "/xblock/", parent=parent, json=body)
        locator = result.get("locator") if isinstance(result, dict) else None
        self._locator(locator, category)
        return locator

    def get_grader_type(self, locator: str) -> str | None:
        path = self._locator(locator, "sequential")
        result = self._request("GET", "/xblock/" + path, params={"fields": "graderType"})
        return result.get("graderType") if isinstance(result, dict) else None

    def set_grader_type(self, locator: str, grader: str) -> None:
        path = self._locator(locator, "sequential")
        self._request("POST", "/xblock/" + path, parent=locator, json={"graderType": grader})

    def save_exam_problem(self, parent: str, locator: str, xml: str, markdown: str) -> None:
        self._locator(parent, "vertical")
        path = self._locator(locator, "problem")
        self._request("POST", "/xblock/" + path, parent=parent,
                      headers={"X-HTTP-Method-Override": "PUT"},
                      json={"data": xml, "metadata": {"markdown": markdown}})

    def delete_vertical(self, locator: str) -> None:
        path = self._locator(locator, "vertical")
        self._request("DELETE", "/xblock/" + path, parent=locator)

    def _submit_poll_or_survey(self, parent: str, locator: str, category: str, fields: dict[str, Any]) -> None:
        self._locator(parent, "vertical")
        path = self._locator(locator, category)
        body = json.dumps(fields, ensure_ascii=False).encode("utf-8")
        self._request("POST", "/xblock/" + path + "/handler/studio_submit", parent=parent, data=body,
                      headers={"Content-Type": "application/x-www-form-urlencoded; charset=UTF-8"})

    def configure_poll(self, parent: str, locator: str, fields: dict[str, Any]) -> None:
        self._submit_poll_or_survey(parent, locator, "poll", fields)

    def configure_survey(self, parent: str, locator: str, fields: dict[str, Any]) -> None:
        self._submit_poll_or_survey(parent, locator, "survey", fields)

    def configure_discussion(self, parent: str, locator: str, fields: dict[str, Any]) -> None:
        self._locator(parent, "vertical")
        path = self._locator(locator, "discussion")
        body = json.dumps(fields, ensure_ascii=False).encode("utf-8")
        self._request("POST", "/xblock/" + path + "/handler/submit_studio_edits", parent=parent, data=body,
                      headers={"Content-Type": "application/x-www-form-urlencoded; charset=UTF-8"})

    def configure_word_cloud(self, parent: str, locator: str, fields: dict[str, Any]) -> None:
        self._locator(parent, "vertical")
        path = self._locator(locator, "word_cloud")
        self._request("POST", "/xblock/" + path, parent=parent,
                      headers={"X-HTTP-Method-Override": "PUT"}, json={"metadata": fields})

    def configure_debate(self, parent: str, locator: str, fields: dict[str, Any]) -> None:
        self._locator(parent, "vertical")
        path = self._locator(locator, "debate")
        body = json.dumps(fields, ensure_ascii=False).encode("utf-8")
        self._request("POST", "/xblock/" + path + "/handler/save_debate", parent=parent, data=body,
                      headers={"Content-Type": "application/x-www-form-urlencoded; charset=UTF-8"})

    def reorder_children(self, parent: str, children: list[str]) -> None:
        path = self._locator(parent, "vertical")
        for child in children:
            self._locator(child)
        self._request("PUT", "/xblock/" + path, parent=parent, json={"children": children})

    def publish_vertical(self, locator: str) -> None:
        path = self._locator(locator, "vertical")
        self._request("POST", "/xblock/" + path, parent=locator,
                      headers={"X-HTTP-Method-Override": "PATCH"}, json={"publish": "make_public"})

    def publish_sequential(self, locator: str) -> None:
        path = self._locator(locator, "sequential")
        self._request("POST", "/xblock/" + path, parent=locator,
                      headers={"X-HTTP-Method-Override": "PATCH"}, json={"publish": "make_public"})
