"""Canvas validation and execution must agree on the exact edited definition."""

from copy import deepcopy
from functools import partial
import json
from pathlib import Path
import unittest
from unittest.mock import Mock

from orchpact.canvas import CanvasAPI, RequestError
from orchpact.compiler import CompileError
from orchpact.executor import Executor
from plugin_fixture import installed_word, word_at


class CanvasContractTests(unittest.TestCase):
    def setUp(self):
        path = Path(__file__).resolve().parents[1] / "tests/fixtures/workflows/report-assistant/workflow.json"
        self.source = json.loads(path.read_bytes())
        self.executor = Mock()
        self.executor.models = None
        self.executor.start_trial.side_effect = partial(Executor.start_trial, self.executor)
        self.executor._start.return_value = {}
        self.executor.submit.return_value = {}
        self.api = CanvasAPI(self.source, self.executor, workspace_id="studio", actor_id="author")
        self.inputs = {"topic": "标题", "material": "材料", "format": "docx"}

    def test_run_receives_the_compiled_edited_instruction_not_the_example(self):
        edited = deepcopy(self.source)
        edited["workflows"]["report@3"]["nodes"]["render"]["CALL"]["args"]["title"] = "$in.topic"
        receipt = self.api.dispatch("POST", "/api/compile", {"definition": edited})
        self.api.dispatch("POST", "/api/runs", {"definition": edited, "inputs": self.inputs,
                                                "program_sha256": receipt["program_sha256"]})
        (program, inputs, workspace, actor, key), options = self.executor._start.call_args
        self.assertEqual(inputs, self.inputs)
        self.assertEqual((workspace, actor, key), ("studio", "author", None))
        self.assertEqual(options["source"], edited)
        self.assertEqual(program["format"], "orchpact.ir.v1")
        row = next(row for row in program["instructions"] if row["node"] == "render")
        self.assertEqual(row["operand"]["args"]["title"], "$in.topic")
        self.assertEqual(program["program_sha256"], receipt["program_sha256"])
        self.assertNotIn("nodes", program["workflows"]["report@3"])

    def test_editor_cannot_start_a_changed_or_invalid_definition_with_old_receipt(self):
        digest = self.api.dispatch("POST", "/api/compile", {"definition": self.source})["program_sha256"]
        edited = deepcopy(self.source)
        nodes = edited["workflows"]["report@3"]["nodes"]
        nodes["render"]["CALL"]["args"]["title"] = "$in.topic"
        payload = {"definition": edited, "program_sha256": digest, "inputs": self.inputs}
        with self.assertRaises(RequestError) as rejected:
            self.api.dispatch("POST", "/api/runs", payload)
        self.assertEqual(rejected.exception.status, 409)
        nodes["choose"]["cases"]["docx"]["to"] = "wait_text"
        with self.assertRaises(CompileError) as rejected:
            self.api.dispatch("POST", "/api/runs", payload)
        self.assertEqual(rejected.exception.diagnostic["edge"]["branch"], "docx")
        self.executor._start.assert_not_called()

    def test_node_trace_is_a_read_only_request_with_the_canvas_identity(self):
        run_id = "c47a310a-f32e-40f6-9731-65e099e2ae48"
        path = f"/api/runs/{run_id}/trace/write%402/outline"
        self.assertIs(self.api.dispatch("GET", path), self.executor.trial_trace.return_value)
        self.executor.trial_trace.assert_called_once_with(run_id, workspace_id="studio", actor_id="author",
                app_id="report-assistant", workflow="write@2", node="outline")
        for method, invalid in (("POST", path), ("GET", path.replace("write%402", "write%2F2"))):
            with self.assertRaises(RequestError) as hidden:
                self.api.dispatch(method, invalid)
            self.assertEqual(hidden.exception.status, 404)
        self.executor.trial_trace.assert_called_once()
        self.executor.start.assert_not_called()
        self.executor.submit.assert_not_called()

    def test_word_preview_shows_file_paragraphs_after_the_title_input_is_rewired(self):
        word = word_at(self.enterContext(installed_word()))
        render = word.binding
        payload = render.invoke(prompt=None, args={"title": "实际交付标题", "body": "一行材料\n第二行"})
        candidate = {"source": {"value": {"title": "原稿标题"}}, "payload": payload}
        self.executor.get.return_value = {"status": "waiting", "candidate": candidate}
        self.executor.plugins.presentation.side_effect = lambda *, view, **identity: word.present(view["candidate"])
        display = self.api.dispatch("GET", "/api/runs/c3a347f0-1ee4-4d22-9384-c2a2e9ee62e6")
        self.assertEqual(display["preview_paragraphs"], ["实际交付标题", "一行材料", "第二行"])
        self.assertIs(display["candidate"], candidate)
        self.assertNotIn("preview_paragraphs", self.executor.get.return_value)

    def test_actions_only_take_binding_and_fields_from_request(self):
        path = "/api/runs/99268340-3515-48d0-997a-e3970ec882c5/actions"
        body = {"kind": "revise", "binding": {"candidate_id": "original"}, "fields": {"note": "更新"}, "request_key": "1"}
        with self.assertRaises(RequestError):
            self.api.dispatch("POST", path, {**body, "actor_id": "client"})
        with self.assertRaises(RequestError):
            self.api.dispatch("POST", path, {**body, "kind": "confirm", "fields": {}})
        self.api.dispatch("POST", path, body)
        positional, named = self.executor.submit.call_args
        self.assertEqual(positional[1]["binding"], body["binding"])
        self.assertEqual(named, {"workspace_id": "studio", "actor_id": "author",
                                 "channel": "form", "request_key": "1"})
