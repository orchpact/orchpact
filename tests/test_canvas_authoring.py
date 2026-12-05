"""Natural-language proposals remain drafts until the author publishes a verified canvas revision."""

from copy import deepcopy
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
from runpy import run_path
from threading import Thread
import unittest
from tempfile import TemporaryDirectory

from orchpact.bindings import OfflineBinding
from orchpact.canvas import CanvasAPI
from orchpact.compiler import CompileError, compile_workflow
from orchpact.executor import ExecutionError
from legacy_host import LegacyExecutor as Executor
from orchpact.plugins import PluginCatalog
from orchpact.store import PostgresStore
from orchpact.workspace_models import WorkspaceModels
from orchpact.workspace_plugins import WorkspacePlugins
from pg_cluster import isolated_postgres


EXAMPLE = Path(__file__).resolve().parents[1] / "tests/fixtures/workflows/report-assistant"


class CanvasAuthoringTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store = PostgresStore(cls.enterClassContext(isolated_postgres(legacy_metering=True)))
        cls.store.install()

    def setUp(self):
        self.source = json.loads((EXAMPLE / "workflow.json").read_text())
        bindings = run_path(str(EXAMPLE / "offline_bindings.py"))["offline_bindings"]()
        self.engine = Executor(self.store, bindings, plugins=WorkspacePlugins(self.store, PluginCatalog(paths=[])))
        model = run_path(str(EXAMPLE / "author_model.py"))["offline_author_model"]()
        self.canvas = CanvasAPI(self.source, self.engine, actor_id="author", workspace_id=self.id(), author_model=model)

    def publish(self, source, digest):
        return self.canvas.dispatch("POST", "/api/releases", {"definition": source, "program_sha256": digest})

    def counts(self):
        with self.store.transaction() as conn:
            return conn.execute("""SELECT
                (SELECT count(*) FROM orchpact_releases WHERE workspace_id = %s) AS releases,
                (SELECT count(*) FROM orchpact_runs WHERE workspace_id = %s) AS runs""",
                                (self.id(), self.id())).fetchone()

    def test_parse_edit_compile_and_publish_are_distinct_commands(self):
        original = self.canvas.dispatch("POST", "/api/compile", {"definition": self.source})
        first = self.publish(self.source, original["program_sha256"])
        self.assertEqual(first["version"], 1)
        proposed = self.canvas.dispatch("POST", "/api/parse", {
            "description": "根据主题和材料写报告，只交付纯文本。用户预览后可以要求修改，确认后交付。",
            "definition": self.source,
        })
        self.assertEqual(proposed["diagnostics"], [])
        source = proposed["definition"]
        self.assertEqual(self.counts(), {"releases": 1, "runs": 0})
        program = compile_workflow(source)
        self.assertEqual(proposed["program_sha256"], program["program_sha256"])
        self.assertNotEqual(program["program_sha256"], original["program_sha256"])
        self.assertEqual(source["workflows"][source["application"]["entry"]]["inputs"]["format"]["enum"], ["text"])
        self.assertEqual(self.canvas.dispatch("GET", "/api/workflow")["definition"], self.source)
        # Edit the generated CALL's topic input. The parse receipt is now stale.
        edited = deepcopy(source)
        edited["workflows"]["write@2"]["nodes"]["compose"]["CALL"]["args"]["topic"] = "$in.material"
        with self.assertRaises(ExecutionError) as rejected:
            self.publish(edited, proposed["program_sha256"])
        self.assertEqual(rejected.exception.code, "stale_compilation")
        checked = self.canvas.dispatch("POST", "/api/compile", {"definition": edited})
        self.assertEqual(self.counts(), {"releases": 1, "runs": 0})
        second = self.publish(edited, checked["program_sha256"])
        self.assertEqual(second["version"], 2)
        inputs = {"topic": "原主题", "material": "新标题来源", "format": "text"}
        for version, expected in [(1, "原主题"), (2, "新标题来源")]:
            view = self.canvas.releases.start("report-assistant", version, inputs, workspace_id=self.id(), actor_id="user")
            self.assertEqual(view["candidate"]["source"]["value"]["title"], expected + "（初稿）")

    def test_proposal_diagnostics_survive_handoff_to_editor_and_block_publication(self):
        def wrong_interface(source):
            source["resources"]["word"]["interface"] = "document.word.imagined@1"

        def wrong_port(source):
            source["workflows"]["report@3"]["nodes"]["render"]["next"]["args"]["file"] = "$draft.body"

        for change in (wrong_interface, wrong_port):
            with self.subTest(change=change.__name__):
                output = deepcopy(self.source)
                change(output)
                self.canvas.author_model = OfflineBinding("core.text", "fixture.invalid@1",
                    lambda *, prompt, args: json.dumps(output))
                result = self.canvas.dispatch("POST", "/api/parse", {"description": "生成报告助手", "definition": self.source})
                self.assertIsNone(result["program_sha256"])
                self.assertEqual(result["definition"], output)
                diagnostic = result["diagnostics"][0]
                if change is wrong_interface:
                    # A syntactically valid but nonexistent interface can pass type checking alone.
                    self.assertTrue(compile_workflow(output)["program_sha256"])
                    self.assertEqual(diagnostic["source_path"], "resources.word.interface")
                    self.assertEqual((diagnostic["workflow"], diagnostic["node"]), ("report@3", "render"))
                else:
                    edge = diagnostic["edge"]
                    self.assertEqual((edge["workflow"], edge["node"], edge["target"], edge["port"]),
                                     ("report@3", "render", "wait_word", "file"))
                with self.assertRaises(CompileError):
                    self.canvas.dispatch("POST", "/api/compile", {"definition": output})
                with self.assertRaises(CompileError):
                    self.publish(output, "0" * 64)
        self.assertEqual(self.counts(), {"releases": 0, "runs": 0})

    def test_configured_text_endpoint_is_checked_by_the_same_compiler_offline(self):
        requests = []
        good = deepcopy(self.source)
        good["workflows"]["report@3"]["nodes"]["render"]["CALL"]["args"]["title"] = "$in.topic"
        forged = deepcopy(good)
        forged["resources"]["word"]["interface"] = "document.unknown@1"
        outputs = iter([forged, good])

        class LocalModel(BaseHTTPRequestHandler):
            def do_POST(self):
                envelope = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                requests.append((self.path, envelope))
                message = json.dumps(next(outputs), ensure_ascii=False)
                response = json.dumps({"choices": [{"message": {"content": message}}]}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(response)))
                self.end_headers()
                self.wfile.write(response)

        with HTTPServer(("127.0.0.1", 0), LocalModel) as endpoint:
            thread = Thread(target=endpoint.serve_forever, kwargs={"poll_interval": 0.02})
            thread.start()
            try:
                self.engine.models = WorkspaceModels(self.store, self.enterContext(TemporaryDirectory()))
                self.canvas.dispatch("POST", "/api/model", {
                    "endpoint": f"http://127.0.0.1:{endpoint.server_port}/v1/chat/completions", "model": "test-author",
                })
                payload = {"description": "用报告主题作 Word 标题", "definition": self.source}
                invalid = self.canvas.dispatch("POST", "/api/parse", {**payload, "request_key": "generate-a"})
                valid = self.canvas.dispatch("POST", "/api/parse", {**payload, "request_key": "generate-b"})
            finally:
                endpoint.shutdown()
                thread.join()
        self.assertEqual(invalid["diagnostics"][0]["source_path"], "resources.word.interface")
        self.assertIsNone(invalid["program_sha256"])
        self.assertEqual(valid["diagnostics"], [])
        self.assertEqual(valid["program_sha256"], compile_workflow(good)["program_sha256"])
        self.assertEqual(len(requests), 2)
        path, envelope = requests[0]
        self.assertEqual((path, envelope["model"]), ("/v1/chat/completions", "test-author"))
        context = json.loads(envelope["messages"][1]["content"])
        self.assertEqual(context["description"], payload["description"])
        self.assertEqual(context["definition"], self.source)
        self.assertEqual(self.counts(), {"releases": 0, "runs": 0})
