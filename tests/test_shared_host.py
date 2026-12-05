"""Shared workspace authentication and global quota use a disposable PostgreSQL cluster."""
from runpy import run_path

from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from http.cookies import SimpleCookie
import json
from pathlib import Path
import re
from threading import Event
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

from orchpact.app_http import PublishedAppAPI
from orchpact.canvas import CanvasAPI, create_app_server, create_server
from orchpact.compiler import compile_workflow
from orchpact.executor import ExecutionError
from legacy_host import LegacyExecutor as Executor
from orchpact.hosting import WorkspaceAccess
from orchpact.model_calls import authoring_binding
from orchpact.releases import Releases
from orchpact.store import PostgresStore
from orchpact.workspace_models import ModelError, ModelRequestRejected, WorkspaceModels, WorkspaceTextModel
from pg_cluster import isolated_postgres
from test_application_http import listening, request


SOURCE = Path(__file__).resolve().parents[1] / "tests/fixtures/workflows/report-assistant/workflow.json"
_form = run_path(str(SOURCE.parent / "application.py"))
report_form = _form["report_form"]
supports_report_form = _form["supports_report_form"]
PAGE = "/apps/report-assistant/v/1"
API = "/api" + PAGE
AUTHOR = {"Host": "author.test", "Origin": "https://author.test"}
APP = {"Host": "app.test", "Origin": "https://app.test"}
INPUTS = {"topic": "研发", "material": "验收", "format": "text"}


def login(port, headers, code, target):
    client = HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        client.request("POST", "/login", body=urlencode({"code": code, "next": target}),
                       headers={**headers, "Content-Type": "application/x-www-form-urlencoded"})
        result = client.getresponse()
        return result.status, dict(result.getheaders()), result.read().decode()
    finally:
        client.close()


class SharedHostTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store = PostgresStore(cls.enterClassContext(isolated_postgres(legacy_metering=True)), require_model_quota=True)
        cls.store.install()

    def setUp(self):
        self.workspace = self.id()
        self.access = WorkspaceAccess(self.store, self.workspace)
        self.models = WorkspaceModels(self.store)
        self.models.configure(self.workspace, endpoint="http://127.0.0.1:9999/completions", model="fixture")
        self.source = json.loads(SOURCE.read_bytes())
        self.program = compile_workflow(self.source)
        self.executor = Executor(self.store, {}, models=self.models)

    def servers(self):
        releases = Releases(self.executor)
        releases.publish(self.source, self.program["program_sha256"], workspace_id=self.workspace)
        author = CanvasAPI(self.source, self.executor, workspace_id=self.workspace, actor_id="unused",
                           app_origin=APP["Origin"])
        app = PublishedAppAPI(releases, self.executor, workspace_id=self.workspace,
                              app_id="report-assistant", form=report_form, form_supports=supports_report_form)
        editor = self.enterContext(listening(create_server(author, port=0, app_origin=APP["Origin"],
                                                           access=self.access, origin=AUTHOR["Origin"])))
        reader = self.enterContext(listening(create_app_server(app, port=0, access=self.access, origin=APP["Origin"])))
        return editor, reader

    def browser(self, port, headers, principal, surface, target):
        invited = self.access.issue(principal, surface)
        status, response, _ = login(port, headers, invited["code"], target)
        self.assertEqual((status, response["Location"]), (303, target))
        cookie = SimpleCookie(response["Set-Cookie"])[f"__Host-orchpact_{surface}"]
        self.assertTrue(cookie["secure"])
        self.assertTrue(cookie["httponly"])
        self.assertEqual(cookie["path"], "/")
        self.assertFalse(cookie["domain"])
        self.assertNotEqual(cookie.value, invited["code"])
        self.assertEqual(login(port, headers, invited["code"], target)[0], 401)
        return invited, {**headers, "Cookie": f"{cookie.key}={cookie.value}"}

    def test_shared_http_requires_members_and_rechecks_revocation(self):
        editor, reader = self.servers()
        self.assertEqual(request(reader, "/healthz", headers=APP)[0], 503)
        self.access.quota(2)
        self.assertEqual(request(reader, "/healthz", headers=APP)[0], 200)
        self.assertEqual(request(reader, API)[0], 403)
        self.assertEqual(request(reader, API + "/me", headers={**APP, "X-Actor": "account:alice"})[0], 401)
        status, headers, _ = request(reader, PAGE + "?run=example", headers=APP)
        self.assertEqual(status, 303)
        self.assertIn("next=%2Fapps%2Freport-assistant%2Fv%2F1%3Frun%3Dexample", headers["Location"])
        status, _, page = request(reader, headers["Location"], headers=APP)
        self.assertEqual(status, 200)
        self.assertIn('name="next" value="' + PAGE + '?run=example"', page)

        self.access.grant("alice", "reader")
        with self.assertRaises(ValueError):
            self.access.issue("alice", "author")
        invite, context = self.browser(reader, APP, "alice", "app", PAGE)
        _, second = self.browser(reader, APP, "alice", "app", PAGE)
        for session in (context, second):
            status, _, body = request(reader, API + "/me", headers=session)
            self.assertEqual((status, json.loads(body)["actor_id"]), (200, "account:alice"))
        self.assertEqual(request(editor, "/api/workflow",
                                 headers={**AUTHOR, "Cookie": context["Cookie"]})[0], 401)

        _, _, html = request(reader, PAGE, headers=context)
        token = re.search(r'name="app-token" content="([^"]+)"', html)[1]
        submit_headers = {**context, "X-App-Token": token}
        data = {"inputs": INPUTS, "request_key": "initial"}
        foreign = {**submit_headers, "Origin": AUTHOR["Origin"]}
        self.assertEqual(request(reader, API + "/runs", body=data, headers=foreign)[0], 403)
        with patch.object(WorkspaceTextModel, "invoke_record", return_value={"title": "研发", "body": "验收"}):
            status, _, response = request(reader, API + "/runs", body=data, headers=submit_headers)
        self.assertEqual(status, 200, response)
        run = API + "/runs/" + json.loads(response)["run_id"]
        self.assertEqual(request(reader, run, headers=second)[0], 200)

        self.access.grant("bob", "reader")
        _, other = self.browser(reader, APP, "bob", "app", PAGE)
        self.assertEqual(request(reader, run, headers=other)[0], 404)
        self.assertTrue(self.access.revoke_session(invite["session_id"]))
        self.assertEqual(request(reader, run, headers=context)[0], 401)
        self.assertEqual(request(reader, run, headers=second)[0], 200)
        self.store.grant_role(self.workspace, "account:alice", "reviewer")
        self.access.revoke("alice")
        self.access.grant("alice", "reader")
        self.assertEqual(request(reader, run, headers=second)[0], 401)
        with self.store.transaction() as conn:
            self.assertFalse(self.store.has_role(conn, self.workspace, "account:alice", "reviewer"))

    def test_author_identity_and_admin_only_model_configuration(self):
        editor, _ = self.servers()
        self.access.grant("alice", "author")
        _, headers = self.browser(editor, AUTHOR, "alice", "author", "/")
        _, _, html = request(editor, "/", headers=headers)
        csrf = re.search(r'name="canvas-token" content="([^"]+)"', html)[1]
        headers["X-Canvas-Token"] = csrf
        model = {"endpoint": "http://127.0.0.1:9999/completions", "model": "changed"}
        self.assertEqual(request(editor, "/api/model", body=model, headers=headers)[0], 403)
        draft = {"id": "owned", "title": "独立草稿"}
        self.assertEqual(request(editor, "/api/applications", body=draft, headers=headers)[0], 200)

        self.access.grant("bob", "admin")
        _, admin_headers = self.browser(editor, AUTHOR, "bob", "author", "/")
        status, _, body = request(editor, "/api/applications", headers=admin_headers)
        self.assertEqual(status, 200)
        self.assertEqual([app["id"] for app in json.loads(body)["applications"]], ["report-assistant"])
        _, _, html = request(editor, "/", headers=admin_headers)
        admin_headers["X-Canvas-Token"] = re.search(r'name="canvas-token" content="([^"]+)"', html)[1]
        self.assertEqual(request(editor, "/api/model", body=model, headers=admin_headers)[0], 200)

    def author_call(self, key):
        return authoring_binding(self.store, self.models.author(self.workspace), workspace_id=self.workspace,
                                 actor_id="account:alice", request_key=key).invoke(prompt="draft", args={})

    def test_quota_serializes_author_and_runtime_reservations(self):
        self.access.quota(1)
        received, complete = Event(), Event()

        def author_reply(*_, **__):
            received.set()
            self.assertTrue(complete.wait(5))
            return "draft"

        with patch.object(WorkspaceTextModel, "invoke", side_effect=author_reply) as text:
            with patch.object(WorkspaceTextModel, "invoke_record", return_value={"title": "研发", "body": "验收"}) as record:
                with ThreadPoolExecutor(max_workers=1) as worker:
                    author = worker.submit(self.author_call, "draft")
                    try:
                        self.assertTrue(received.wait(5))
                        with self.assertRaises(ExecutionError) as blocked:
                            self.executor.start(self.program, INPUTS, workspace_id=self.workspace,
                                                actor_id="account:bob", request_key="run")
                        self.assertEqual(blocked.exception.code, "workspace_quota_exceeded")
                        record.assert_not_called()
                    finally:
                        complete.set()
                    self.assertEqual(author.result(timeout=5), "draft")
                self.assertEqual(self.author_call("draft"), "draft")
                text.assert_called_once()
                self.access.quota(2)
                response = self.executor.start(self.program, INPUTS, workspace_id=self.workspace,
                                               actor_id="account:bob", request_key="run")
                self.assertEqual(response["status"], "waiting")
                record.assert_called_once()
        self.assertEqual(self.access.quota(), {"credit_limit": 2, "used_credits": 2})

    def test_quota_releases_rejections_and_preserves_unknown_reservations(self):
        with patch.object(WorkspaceTextModel, "invoke") as remote:
            with self.assertRaises(ExecutionError) as missing:
                self.author_call("missing-quota")
            self.assertEqual(missing.exception.code, "workspace_quota_required")
            remote.assert_not_called()
        self.access.quota(1)
        with patch.object(WorkspaceTextModel, "invoke", side_effect=ModelRequestRejected("denied")):
            with self.assertRaisesRegex(ExecutionError, "denied"):
                self.author_call("denied")
        self.assertEqual(self.access.quota()["used_credits"], 0)
        with patch.object(WorkspaceTextModel, "invoke", side_effect=ModelError("unknown")) as remote:
            for key, code in (("lost", "model_outcome_unknown"), ("lost", "model_outcome_unknown"),
                              ("another", "workspace_quota_exceeded")):
                with self.assertRaises(ExecutionError) as rejected:
                    self.author_call(key)
                self.assertEqual(rejected.exception.code, code)
            remote.assert_called_once()
        self.assertEqual(self.access.quota()["used_credits"], 1)
