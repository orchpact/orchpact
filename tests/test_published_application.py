"""The public app executes only the released graph and resumes the exact published draft."""

from base64 import b64decode
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from runpy import run_path
import unittest
from uuid import uuid4
from xml.etree import ElementTree
from zipfile import ZipFile

from orchpact.app_http import PublishedAppAPI, RequestError
from orchpact.canvas import CanvasAPI, create_app_server
from orchpact.executor import ExecutionError
from legacy_host import LegacyExecutor as Executor
from orchpact.plugins import PluginCatalog
from orchpact.releases import Releases
from orchpact.store import PostgresStore
from orchpact.workspace_plugins import WorkspacePlugins
from pg_cluster import isolated_postgres
from plugin_fixture import installed_word
from test_application_http import listening, request


EXAMPLE = Path(__file__).resolve().parents[1] / "tests/fixtures/workflows" / "report-assistant"
_form = run_path(str(EXAMPLE / "application.py"))
supports_report_form = _form["supports_report_form"]
APP = "report-assistant"
USER = "reader"
INPUTS = {"topic": "秋季试点", "material": "材料校验已完成。", "format": "docx"}


def route(version, tail=""):
    return f"/api/apps/{APP}/v/{version}{tail}"


def command(preview, kind, key, **values):
    return {"kind": kind, "request_key": key, "binding": preview["binding"], "fields": values}


class PublishedApplicationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dsn = cls.enterClassContext(isolated_postgres())
        PostgresStore(cls.dsn).install()
        cls.target = cls.enterClassContext(installed_word())

    def setUp(self):
        self.workspace = str(uuid4())
        self.source = json.loads((EXAMPLE / "workflow.json").read_bytes())
        self.edited = deepcopy(self.source)
        self.edited["workflows"]["report@3"]["nodes"]["render"]["CALL"]["args"]["title"] = "$in.topic"
        self.canvas, self.app = self.services(self.workspace, self.source)

    def services(self, workspace, definition):
        store = PostgresStore(self.dsn)
        plugins = WorkspacePlugins(store, PluginCatalog(paths=[self.target]))
        bindings = run_path(str(EXAMPLE / "offline_bindings.py"))["offline_bindings"]()
        engine = Executor(store, bindings, plugins=plugins)
        canvas = CanvasAPI(definition, engine, workspace_id=workspace, actor_id=USER)
        form = run_path(str(EXAMPLE / "application.py"))["report_form"]
        return canvas, PublishedAppAPI(Releases(engine), engine, app_id=APP, workspace_id=workspace, form=form,
                                       form_supports=supports_report_form)

    def publish(self, canvas, definition):
        digest = canvas.dispatch("POST", "/api/compile", {"definition": definition})["program_sha256"]
        return canvas.dispatch("POST", "/api/releases", {"definition": definition, "program_sha256": digest})

    def start(self, app, version, fmt="docx"):
        return app.dispatch("POST", route(version, "/runs"), {"inputs": {**INPUTS, "format": fmt}}, actor_id=USER)

    def assert_word_title(self, preview, expected):
        payload = b64decode(preview["candidate"]["payload"]["data"], validate=True)
        self.assertEqual(sha256(payload).hexdigest(), preview["binding"]["payload_sha256"])
        with ZipFile(BytesIO(payload)) as docx:
            root = ElementTree.fromstring(docx.read("word/document.xml"))
        w = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
        title = "".join(node.text or "" for node in root.find(".//" + w + "p").iter(w + "t"))
        self.assertEqual(title, expected)
        self.assertEqual(preview["preview_paragraphs"][0], title)

    def test_only_the_trial_owner_in_the_same_workspace_and_application_can_inspect_calls(self):
        published = self.publish(self.canvas, self.source)
        trial = self.canvas.dispatch("POST", "/api/runs", {
            "definition": self.source, "program_sha256": published["program_sha256"],
            "inputs": {**INPUTS, "format": "text"},
        })
        path = f"/api/runs/{trial['run_id']}/trace/write%402/compose"
        record = self.canvas.dispatch("GET", path)
        self.assertEqual(len(record["calls"]), 1)
        self.assertEqual(record["calls"][0]["inputs"]["material"], INPUTS["material"])
        self.assertEqual(record["calls"][0]["source"], "offline")
        self.assertIsNone(record["calls"][0]["raw_response"])
        self.assertIsNone(record["calls"][0]["messages"])

        other_app = deepcopy(self.source)
        other_app["application"]["id"] = "another-assistant"
        for source, space, actor in ((self.source, self.workspace, "another-editor"),
                                     (self.source, "another-workspace", USER),
                                     (other_app, self.workspace, USER)):
            other = CanvasAPI(source, self.canvas.executor, workspace_id=space, actor_id=actor)
            with self.assertRaises(ExecutionError) as hidden:
                other.dispatch("GET", path)
            self.assertEqual(hidden.exception.code, "not_found")

        public_run = self.start(self.app, published["version"], "text")
        with self.assertRaises(ExecutionError) as hidden:
            self.canvas.dispatch("GET", path.replace(trial["run_id"], public_run["run_id"]))
        self.assertEqual(hidden.exception.code, "not_found")
        for trace_url in (path, route(1, path.removeprefix("/api"))):
            with self.assertRaises(RequestError) as hidden:
                self.app.dispatch("GET", trace_url, actor_id=USER)
            self.assertEqual(hidden.exception.status, 404)

    def test_published_versions_and_waiting_candidate_survive_rewiring_and_restart(self):
        self.canvas.dispatch("POST", "/api/plugins/bind", {"alias": "word", "plugin_id": "word-export"})
        first = self.publish(self.canvas, self.source)
        self.assertEqual(first["version"], 1)
        meta = self.app.dispatch("GET", route(1), actor_id=USER)
        self.assertEqual({p["value"]: p["available"] for p in meta["formats"]}, {"text": True, "docx": True})
        text = self.start(self.app, 1, "text")
        self.assertEqual(text["candidate"]["tag"], "text")
        waiting = self.start(self.app, 1)
        expected = waiting["candidate"]["source"]["value"]["title"]
        self.assertNotEqual(expected, INPUTS["topic"])
        self.assert_word_title(waiting, expected)

        with self.assertRaises(ExecutionError) as stale:
            self.canvas.dispatch("POST", "/api/releases", {"definition": self.edited,
                                                          "program_sha256": first["program_sha256"]})
        self.assertEqual(stale.exception.code, "stale_compilation")
        self.assertEqual(self.canvas.dispatch("GET", "/api/releases")["releases"], [first])
        self.assert_word_title(self.start(self.app, 1), expected)
        second = self.publish(self.canvas, self.edited)
        self.assertEqual(second["version"], 2)
        self.assertNotEqual(first["program_sha256"], second["program_sha256"])

        # Fresh store, release service, binding resolver and executor. The editor now sees only its latest draft.
        canvas, app = self.services(self.workspace, self.edited)
        self.assertEqual(canvas.dispatch("GET", "/api/releases")["releases"], [second, first])
        self.assert_word_title(self.start(app, 1), expected)
        self.assert_word_title(self.start(app, 2), INPUTS["topic"])
        base = route(1, "/runs/" + waiting["run_id"])
        self.assertEqual(app.dispatch("GET", base, actor_id=USER), waiting)
        confirm = command(waiting, "confirm", "confirm-original")
        delivery = app.dispatch("POST", base + "/confirm", confirm, actor_id=USER)
        self.assertEqual(delivery["status"], "completed")
        self.assertEqual(delivery["binding"], waiting["binding"])
        self.assertEqual(delivery["candidate"], waiting["candidate"])
        self.assertEqual(app.dispatch("POST", base + "/confirm", confirm, actor_id=USER), delivery)

        old = self.start(app, 1)
        path = route(1, "/runs/" + old["run_id"])
        note = "补充风险和下一步行动"
        revised = app.dispatch("POST", path + "/actions", command(old, "revise", "revise-1", note=note), actor_id=USER)
        self.assertIn(note, revised["preview_paragraphs"][-1])
        self.assertEqual(revised["candidate"]["source"]["derived_from"], old["binding"]["source_revision"])
        self.assert_word_title(revised, revised["candidate"]["source"]["value"]["title"])
        with self.assertRaises(ExecutionError) as superseded:
            app.dispatch("POST", path + "/confirm", command(old, "confirm", "stale"), actor_id=USER)
        self.assertEqual(superseded.exception.code, "stale_binding")
        done = app.dispatch("POST", path + "/confirm", command(revised, "confirm", "done"), actor_id=USER)
        self.assertEqual(done["candidate"], revised["candidate"])

    def test_public_commands_scope_to_owner_workspace_and_version_before_wait_or_receipt(self):
        first = self.publish(self.canvas, self.source)
        self.publish(self.canvas, self.edited)
        other_canvas, other_app = self.services(str(uuid4()), self.source)
        self.publish(other_canvas, self.source)
        ours = self.start(self.app, 1, "text")
        draft = self.canvas.dispatch("POST", "/api/runs", {"definition": self.source,
                                     "program_sha256": first["program_sha256"], "inputs": {**INPUTS, "format": "text"}})
        for app, version, preview, actor in ((self.app, 2, ours, USER), (other_app, 1, ours, USER),
                                             (self.app, 1, ours, "other-user"), (self.app, 1, draft, USER)):
            path = route(version, "/runs/" + preview["run_id"])
            for method, tail, body in (("GET", "", None), ("POST", "/confirm", command(preview, "confirm", "done"))):
                with self.subTest(path=path, method=method, actor=actor), self.assertRaises(ExecutionError) as hidden:
                    app.dispatch(method, path + tail, body, actor_id=actor)
                self.assertEqual(hidden.exception.code, "not_found")
        # The editor has the same workspace and actor in this test, but cannot consume a released run.
        with self.assertRaises(ExecutionError) as hidden:
            self.canvas.dispatch("POST", "/api/runs/" + ours["run_id"] + "/confirm", command(ours, "confirm", "done"))
        self.assertEqual(hidden.exception.code, "not_found")
        final = self.app.dispatch("POST", route(1, "/runs/" + ours["run_id"] + "/confirm"),
                                  command(ours, "confirm", "done"), actor_id=USER)
        self.assertEqual(final["candidate"], ours["candidate"])
        with self.assertRaises(ExecutionError) as hidden:
            self.app.dispatch("POST", route(2, "/runs/" + ours["run_id"] + "/confirm"),
                              command(ours, "confirm", "done"), actor_id=USER)
        self.assertEqual(hidden.exception.code, "not_found")

    def test_public_start_accepts_only_user_inputs(self):
        release = self.publish(self.canvas, self.source)
        for injected in ({"definition": self.edited}, {"program_sha256": release["program_sha256"]},
                         {"version": 2}, {"actor_id": "author"}, {"workspace_id": self.workspace}):
            with self.subTest(injected=next(iter(injected))), self.assertRaises(RequestError) as rejected:
                self.app.dispatch("POST", route(1, "/runs"), {"inputs": INPUTS, **injected}, actor_id=USER)
            self.assertEqual(rejected.exception.status, 400)
        with PostgresStore(self.dsn).transaction() as conn:
            result = conn.execute("SELECT count(*) AS n FROM orchpact_runs WHERE workspace_id=%s", (self.workspace,))
            self.assertEqual(result.fetchone()["n"], 0)

    def test_valid_release_without_report_inputs_uses_its_own_workflow_form(self):
        source = deepcopy(self.source)
        entry = source["application"]["entry"]
        source.update(types={}, resources={}, prompts={})
        del source["review"], source["policies"]
        source["workflows"] = {entry: {"inputs": {"summary": "NonemptyText"}, "output": "NonemptyText",
                                      "effects": {"allow": ["read.args"]}, "entry": "return_summary",
                                      "nodes": {"return_summary": {"RETURN": "$in.summary"}}}}
        release = self.publish(self.canvas, source)
        path = route(release["version"])
        self.assertEqual(self.app.dispatch("GET", path, actor_id=USER)["inputs"], {"summary": "NonemptyText"})
        completed = self.app.dispatch("POST", path + "/runs", {"inputs": {"summary": "已读"}}, actor_id=USER)
        self.assertEqual(completed["result"], "已读")
        with listening(create_app_server(self.app)) as port:
            _, _, html = request(port, path.removeprefix("/api"))
        self.assertIn('name="app-view" content="workflow"', html)

    def test_builtin_release_chooses_its_view_and_actions_from_that_version(self):
        self.publish(self.canvas, self.source)
        reviewed = deepcopy(self.source)
        actions = reviewed["review"]["actions"]
        actions["approve"] = actions.pop("confirm")
        policy = reviewed["policies"]["owner_confirmed"]
        policy.update(actor="workspace.reviewer", event="review.approve")
        flow = reviewed["workflows"][reviewed["application"]["entry"]]
        flow["effects"]["allow"].extend(["wait.reviewer", "accept.reviewer"])
        nodes = flow["nodes"]
        for node in ("wait_text", "wait_word"):
            nodes[node]["AWAIT"]["interaction"] = {"actor": "reviewer", "role": "editor",
                                                    "label": "审核报告", "actions": ["approve", "revise"]}
        nodes["route"]["cases"]["approve"] = nodes["route"]["cases"].pop("confirm")
        nodes["accept"]["params"]["event"] = "Event<review.approve>"
        flow["effects"]["allow"].remove("wait.owner")
        flow["effects"]["allow"].remove("accept.owner")
        self.publish(self.canvas, reviewed)

        # Only the report executor has the bindings for its bundled offline writer.
        engine = self.canvas.executor
        app = PublishedAppAPI(self.app.releases, engine, workspace_id=self.workspace, app_id=APP,
                              form=self.app.form, generic_executor=Executor(engine.store, {}))
        with listening(create_app_server(app)) as port:
            for version, view in ((1, "custom"), (2, "workflow")):
                status, _, html = request(port, route(version).removeprefix("/api"))
                self.assertEqual(status, 200)
                self.assertIn(f'name="app-view" content="{view}"', html)
        self.assertIn("formats", app.dispatch("GET", route(1), actor_id=USER))
        self.assertTrue(app.dispatch("GET", route(2), actor_id=USER)["uses_interactions"])
        waiting = self.start(app, 2, "text")
        self.assertFalse(waiting["can_act"])
        self.assertEqual(waiting["actions"], {})
        reviewer = "editor-a"
        engine.store.grant_role(self.workspace, reviewer, "editor")
        self.assertEqual(app.dispatch("GET", route(1, "/inbox"), actor_id=reviewer)["items"], [])
        task, = app.dispatch("GET", route(2, "/inbox"), actor_id=reviewer)["items"]
        self.assertEqual(task["run_id"], waiting["run_id"])
        path = route(2, "/runs/" + task["run_id"])
        detail = app.dispatch("GET", path, actor_id=reviewer)
        self.assertEqual(set(detail["actions"]), {"approve", "revise"})
        accepted = app.dispatch("POST", path + "/confirm", command(detail, "approve", "approve-v2"), actor_id=reviewer)
        self.assertEqual(accepted["status"], "submitted")
        self.assertEqual(app.dispatch("GET", path, actor_id=USER)["status"], "completed")
