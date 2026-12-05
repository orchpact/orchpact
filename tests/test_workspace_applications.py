"""One host can create and publish independently scoped applications with frozen forms."""

from copy import deepcopy
import json
from pathlib import Path
import unittest

from orchpact.app_http import PublishedAppAPI, RequestError, review_command
from orchpact.canvas import CanvasAPI
from orchpact.compiler import CompileError
from orchpact.executor import ExecutionError
from legacy_host import LegacyExecutor as Executor
from orchpact.flowfile_reader import MAX_BYTES
from orchpact.releases import Releases
from orchpact.store import PostgresStore
from pg_cluster import isolated_postgres


class WorkspaceApplicationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store = PostgresStore(cls.enterClassContext(isolated_postgres()))
        cls.store.install()
        path = Path(__file__).resolve().parents[1] / "tests/fixtures/workflows/report-assistant/workflow.json"
        cls.builtin = json.loads(path.read_text())

    def setUp(self):
        self.engine = Executor(self.store, {})
        self.api = self.editor()
        self.path = "/api/applications/text-copy"
        self.public = PublishedAppAPI(Releases(self.engine), self.engine, workspace_id=self.id(),
                                      app_id=self.builtin["application"]["id"], form=lambda *args: {"custom": True})

    def editor(self, actor="author", workspace=None):
        return CanvasAPI(self.builtin, self.engine, workspace_id=workspace or self.id(), actor_id=actor)

    def create(self):
        return self.api.dispatch("POST", "/api/applications", {"id": "text-copy", "title": "原文",
                                "input_name": "source", "input_label": "输入原文"})

    def test_saved_draft_is_private_revision_checked_and_recovers_in_new_editor(self):
        first = self.create()
        self.assertEqual(first["definition"]["workflows"]["main@1"]["nodes"], {})
        self.assertEqual(self.editor().dispatch("GET", self.path + "/workflow")["definition"], first["definition"])
        for editor in [self.editor("stranger"), self.editor(workspace="other")]:
            self.assertEqual(len(editor.dispatch("GET", "/api/applications")["applications"]), 1)
            with self.assertRaises(RequestError) as missing:
                editor.dispatch("GET", self.path + "/workflow")
            self.assertEqual(missing.exception.status, 404)
        with self.assertRaises(RequestError) as collision:
            self.create()
        self.assertEqual(collision.exception.status, 409)
        source = first["definition"]
        source["workflows"]["main@1"].update(entry="done", nodes={"done": {"RETURN": "$in.source"}})
        save = {"revision": 1, "definition": source}
        self.assertEqual(self.api.dispatch("POST", self.path + "/draft", save)["revision"], 2)
        with self.assertRaises(RequestError) as stale:
            self.api.dispatch("POST", self.path + "/draft", save)
        self.assertEqual(stale.exception.status, 409)

    def test_empty_workspace_publishes_selected_presentation_independently_of_program(self):
        fresh = CanvasAPI(None, self.engine, workspace_id=self.id(), actor_id="author")
        self.assertEqual(fresh.dispatch("GET", "/api/applications"), {"applications": []})
        self.assertIsNone(fresh.dispatch("GET", "/api/workflow")["definition"])
        definition = fresh.dispatch("POST", "/api/applications", {"id": "text-copy", "title": "Copy"})["definition"]
        definition["workflows"]["main@1"].update(entry="done", nodes={"done": {"RETURN": "$in.text"}})
        digest = fresh.dispatch("POST", self.path + "/compile", {"definition": definition})["program_sha256"]
        observed = []
        for theme in ("contrast", "default"):
            definition["presentation"] = {"version": 1, "theme": theme}
            command = {"definition": definition, "program_sha256": digest, "inputs": {"text": "same"},
                       "request_key": theme}
            if observed:
                with self.assertRaises(ExecutionError) as conflict:
                    fresh.dispatch("POST", self.path + "/runs", {**command, "request_key": "contrast"})
                self.assertEqual(conflict.exception.code, "idempotency_conflict")
            first = fresh.dispatch("POST", self.path + "/runs", command)
            self.assertEqual(fresh.dispatch("POST", self.path + "/runs", command), first)
            observed.append(first["run_id"])
        public = PublishedAppAPI(Releases(self.engine), self.engine, workspace_id=self.id(), app_id=None, form=None)
        for version, (run, theme) in enumerate(zip(observed, ("contrast", "default")), start=1):
            response = fresh.dispatch("POST", self.path + "/trials/" + run + "/publish",
                                      {"confirmed": True, "program_sha256": digest})
            self.assertEqual(response["version"], version)
            meta = public.dispatch("GET", "/api" + response["url"], actor_id="reader")
            self.assertEqual(meta["presentation"], {"version": 1, "theme": theme})
            self.assertEqual(meta["program_sha256"], digest)
            self.assertEqual(meta["inputs"], {"text": "NonemptyText"})

    def test_only_confirmed_trial_publishes_and_reader_gets_frozen_input_label(self):
        original = self.create()["definition"]
        flow = original["workflows"]["main@1"]
        flow.update(entry="done", nodes={"done": {"RETURN": "$in.source"}})
        saved = self.api.dispatch("POST", self.path + "/draft", {"revision": 1, "definition": original})
        digest = self.api.dispatch("POST", self.path + "/compile", {"definition": original})["program_sha256"]
        command = {"definition": original, "program_sha256": digest}
        trial = self.api.dispatch("POST", self.path + "/runs", {**command, "inputs": {"source": "试运行正文"}})
        self.assertEqual((trial["status"], trial["result"]), ("completed", "试运行正文"))
        self.assertEqual(self.api.dispatch("GET", self.path + "/releases"), {"releases": []})
        with self.assertRaises(RequestError) as unconfirmed:
            self.api.dispatch("POST", self.path + "/releases", command)
        self.assertEqual(unconfirmed.exception.status, 409)
        with self.assertRaises(ExecutionError) as hidden:
            self.api.dispatch("GET", "/api/runs/" + trial["run_id"])
        self.assertEqual(hidden.exception.code, "not_found")
        with self.assertRaises(RequestError):
            self.api.dispatch("POST", "/api/runs", {**command, "inputs": {"source": "wrong app"}})
        changed = deepcopy(original)
        changed["application"]["input_labels"]["source"] = "新版名称"
        self.api.dispatch("POST", self.path + "/draft", {"revision": saved["revision"], "definition": changed})
        release = self.api.dispatch("POST", self.path + "/trials/" + trial["run_id"] + "/publish",
                                    {"confirmed": True, "program_sha256": digest})
        self.assertEqual((release["version"], release["program_sha256"]), (1, digest))
        url = "/api" + release["url"]
        info = self.public.dispatch("GET", url, actor_id="reader")
        self.assertEqual(info["input_labels"], {"source": "输入原文"})
        self.assertEqual(info["kind"], "workflow")
        self.assertEqual(info["inputs"], {"source": "NonemptyText"})
        self.assertEqual(info["actions"], {})
        self.assertNotIn("program", info)
        result = self.public.dispatch("POST", url + "/runs", {"inputs": {"source": "读者材料"}}, actor_id="reader")
        self.assertEqual(result["result"], "读者材料")
        with self.assertRaises(ExecutionError) as private:
            self.public.dispatch("GET", url + "/runs/" + result["run_id"], actor_id="other-reader")
        self.assertEqual(private.exception.code, "not_found")

    def test_actions_use_the_declared_channel_independent_of_action_name(self):
        rules = {"approve": {"via": ["explicit_confirmation"]}, "supplement": {"via": ["form"]}}
        data = {"kind": "approve", "binding": {}, "fields": {}, "request_key": "one"}
        with self.assertRaises(RequestError):
            review_command(data, "/actions", rules)
        self.assertEqual(review_command(data, "/confirm", rules)[1]["channel"], "explicit_confirmation")
        self.assertEqual(review_command({**data, "kind": "supplement"}, "/actions", rules)[1]["channel"], "form")

    def test_import_preserves_ports_and_prompts_without_granting_a_workspace_plugin(self):
        example = Path(__file__).resolve().parents[1] / "tests/fixtures/workflows/meeting-actions"
        document = (example / "meeting-actions.orchflow").read_text(encoding="utf-8")
        original = json.loads((example / "workflow.json").read_bytes())
        request = {"id": "text-copy", "document": document}
        copy = self.api.dispatch("POST", "/api/applications/import", request)
        original["application"]["id"] = "text-copy"
        self.assertEqual(copy["definition"], original)
        self.assertEqual(self.editor().dispatch("GET", self.path + "/workflow")["definition"], original)
        self.assertEqual(self.api.dispatch("GET", self.path + "/trials")["runs"], [])
        self.assertEqual(self.api.dispatch("GET", self.path + "/releases")["releases"], [])
        with self.assertRaises(CompileError) as missing:
            self.api.dispatch("POST", self.path + "/compile", {"definition": original})
        self.assertEqual(missing.exception.diagnostic["reference"], "owners")
        for id_ in ("text-copy", "report-assistant"):
            with self.subTest(id_=id_), self.assertRaises(RequestError) as collision:
                self.api.dispatch("POST", "/api/applications/import", {**request, "id": id_, "title": "重复导入"})
            self.assertEqual(collision.exception.status, 409)
        self.assertEqual(self.api.dispatch("GET", self.path + "/workflow")["revision"], 1)

    def test_invalid_file_creates_no_application_and_reports_its_error(self):
        example = Path(__file__).resolve().parents[1] / "tests/fixtures/workflows/meeting-actions/meeting-actions.orchflow"
        document = example.read_text(encoding="utf-8")
        for text, status in [("orchflow 1\n !", 422), ("字" * (MAX_BYTES // 3 + 1), 413)]:
            with self.subTest(status=status), self.assertRaises(RequestError) as invalid:
                self.api.dispatch("POST", "/api/applications/import", {"id": "bad", "document": text})
            self.assertEqual(invalid.exception.status, status)
        invalid = document.replace("complete -> result(value = $source.items)", "complete -> result(other = $source.items)")
        with self.assertRaises(CompileError) as bad_edge:
            self.api.dispatch("POST", "/api/applications/import", {"id": "bad", "document": invalid})
        self.assertEqual(bad_edge.exception.diagnostic["edge"]["target"], "result")
        self.assertEqual([app["id"] for app in self.api.dispatch("GET", "/api/applications")["applications"]],
                         ["report-assistant"])
