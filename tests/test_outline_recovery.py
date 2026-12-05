"""Recover a report with the original Word inputs after the model fails at its outline port."""

from base64 import b64decode
from io import BytesIO
import json
from pathlib import Path
from runpy import run_path
import unittest
from xml.etree import ElementTree
from zipfile import ZipFile

from orchpact.canvas import CanvasAPI
from orchpact.executor import ExecutionError
from legacy_host import LegacyExecutor as Executor
from orchpact.plugins import PluginCatalog
from orchpact.store import PostgresStore
from orchpact.workspace_plugins import WorkspacePlugins
from pg_cluster import isolated_postgres
from plugin_fixture import installed_word
from workspace_model_fixture import FixtureHandler, report_model


EXAMPLE = Path(__file__).resolve().parents[1] / "tests/fixtures/workflows" / "report-assistant"
INPUTS = {
    "topic": "虚构小镇的故事架构",
    "material": "# 构思笔记\n\n> 叙事分为起因、调查和揭示三个阶段。\n\n- 交付内容是章节安排。",
    "format": "docx",
}
OUTLINE = "1. 展示小镇停电带来的疑问。\n2. 对比居民口述，找到线索。"
NO_FORM = {"inputs": None, "request_key": None}


class FirstOutlineFailure(FixtureHandler):
    def do_POST(self):
        self.server.request_ids.append(self.headers.get("Idempotency-Key"))
        attempt = len(self.server.request_ids)
        if attempt > 2:
            return super().do_POST()
        envelope = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.outline_args.append(json.loads(envelope["messages"][-1]["content"]))
        if self.server.drop_response:
            self.close_connection = True
            return
        # Emulate a completed generation with the wrong field. Its contents must stay out of diagnostics.
        result = json.dumps({"sections": ["private-fixture-section"]}) if attempt == 1 else OUTLINE
        body = json.dumps({"choices": [{"message": {"role": "assistant", "content": result}}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class OutlineRecoveryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store = PostgresStore(cls.enterClassContext(isolated_postgres(legacy_metering=True)))
        cls.store.install()
        cls.site = cls.enterClassContext(installed_word())

    def setUp(self):
        self.remote = self.enterContext(report_model())
        self.remote.RequestHandlerClass = FirstOutlineFailure
        self.remote.request_ids = []
        self.remote.outline_args = []
        self.remote.drop_response = False
        source = json.loads((EXAMPLE / "workflow.json").read_bytes())
        author = run_path(str(EXAMPLE / "author_model.py"))["offline_author_model"]()
        plugins = WorkspacePlugins(self.store, PluginCatalog(paths=[self.site]))
        engine = Executor(self.store, {}, plugins=plugins)
        self.canvas = CanvasAPI(source, engine, workspace_id=self.id(), actor_id="editor", author_model=author)
        self.canvas.dispatch("POST", "/api/plugins/bind", {"alias": "word", "plugin_id": "word-export"})
        proposal = self.canvas.dispatch("POST", "/api/parse", {"definition": source, "description": "先列提纲，再按提纲写报告"})
        self.assertEqual(proposal["diagnostics"], [])
        self.command = {"definition": proposal["definition"], "program_sha256": proposal["program_sha256"], "inputs": INPUTS}
        self.canvas.dispatch("POST", "/api/model", {"endpoint": self.remote.endpoint, "model": "offline-report"})

    def start(self, key):
        return self.canvas.dispatch("POST", "/api/runs", {**self.command, "request_key": key})

    def recover(self, key, *, canvas=None, digest=None):
        return (canvas or self.canvas).dispatch("POST", "/api/runs/failed-start-inputs", {
            "request_keys": [key], "program_sha256": digest or self.command["program_sha256"],
        })

    def test_mismatched_outline_can_be_explicitly_regenerated_without_republishing(self):
        for _ in range(2):
            with self.assertRaises(ExecutionError) as raised:
                self.start("first-attempt")
            self.assertEqual(raised.exception.code, "model_response_invalid")
            for coordinate in ("outline", "Outline", "points"):
                self.assertIn(coordinate, str(raised.exception))
            self.assertNotIn("private-fixture-section", str(raised.exception))
        self.assertEqual(len(self.remote.request_ids), 1)
        expected_args = {"topic": INPUTS["topic"], "material": INPUTS["material"]}
        self.assertEqual(self.remote.outline_args, [expected_args])

        form = self.recover("first-attempt")
        self.assertEqual(form, {"inputs": INPUTS, "request_key": "first-attempt"})
        self.assertEqual(self.recover("another-key"), NO_FORM)
        self.assertEqual(self.recover("first-attempt", digest="0" * 64), NO_FORM)
        for space, actor in ((self.id(), "other-editor"), ("other-workspace", "editor")):
            other = CanvasAPI(self.canvas.definition, self.canvas.executor, workspace_id=space, actor_id=actor)
            self.assertEqual(self.recover("first-attempt", canvas=other), NO_FORM)
        self.assertEqual(len(self.remote.request_ids), 1)

        preview = self.start("explicit-new-generation")
        self.assertEqual(self.start("explicit-new-generation"), preview)
        self.assertEqual(preview["status"], "waiting")
        self.assertEqual(self.recover("explicit-new-generation"), NO_FORM)
        draft, = self.remote.calls
        self.assertEqual(draft[0], "draft")
        self.assertEqual(self.remote.outline_args, [expected_args, expected_args])
        self.assertEqual(draft[2]["outline"], OUTLINE)
        self.assertEqual(draft[2]["material"], INPUTS["material"])
        self.assertEqual(len(set(self.remote.request_ids)), 3)
        self.assertNotIn(None, self.remote.request_ids)

        final = self.canvas.dispatch("POST", f"/api/runs/{preview['run_id']}/confirm", {
            "kind": "confirm", "fields": {}, "binding": preview["binding"], "request_key": "accept",
        })
        self.assertEqual(final["status"], "completed")
        self.assertEqual(final["candidate"], preview["candidate"])
        self.assertEqual(final["candidate"]["tag"], "docx")
        with ZipFile(BytesIO(b64decode(final["candidate"]["payload"]["data"], validate=True))) as document:
            root = ElementTree.fromstring(document.read("word/document.xml"))
        text = "\n".join(node.text or "" for node in root.findall(".//{*}t"))
        self.assertIn(draft[2]["outline"], text)
        self.assertIn("交付内容是章节安排", text)
        self.assertEqual(len(self.remote.request_ids), 3)
        self.assertEqual(self.canvas.dispatch("GET", "/api/releases")["releases"], [])

    def test_lost_provider_response_keeps_the_original_request_unresolved(self):
        self.remote.drop_response = True
        for _ in range(2):
            with self.assertRaises(ExecutionError) as lost:
                self.start("same-command")
            self.assertEqual(lost.exception.code, "model_outcome_unknown")
        self.assertEqual(len(self.remote.request_ids), 1)
        self.assertEqual(self.recover("same-command"), NO_FORM)
        self.assertEqual(self.remote.calls, [])
