"""Contracts at the boundary between a compiled instruction table and its offline resources."""

from copy import deepcopy
import json
from pathlib import Path
from runpy import run_path
import unittest

from orchpact.bindings import OfflineBinding
from orchpact.compiler import compile_workflow
from orchpact.machine import ExecutionError, drive, initialize, resume
from orchpact.review import validate_action
from plugin_fixture import installed_word, word_at


EXAMPLE = Path(__file__).resolve().parents[1] / "tests/fixtures/workflows/report-assistant"
INPUTS = {"topic": "年报", "material": "收入增长"}


class MachineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.word_target = cls.enterClassContext(installed_word())

    def setUp(self):
        self.source = json.loads((EXAMPLE / "workflow.json").read_text(encoding="utf-8"))
        self.program = json.loads(json.dumps(compile_workflow(self.source)))
        self.bindings = run_path(str(EXAMPLE / "offline_bindings.py"))["offline_bindings"]()
        self.bindings["word"] = word_at(self.word_target).binding

    def confirm(self, state):
        wait = state["wait"]
        checked = validate_action(self.program["review"], dict(wait["binding"], status="open", owner_id="usr"),
                                  {"kind": "confirm", "binding": wait["binding"], "fields": {}},
                                  actor_id="usr", channel="explicit_confirmation")
        resume(self.program, state, checked)

    def test_only_compiled_snapshot_with_matching_hash_can_start(self):
        with self.assertRaisesRegex(ExecutionError, "compiled"):
            initialize(self.source, INPUTS)
        self.program["prompts"]["edit"] += "changed"
        with self.assertRaisesRegex(ExecutionError, "SHA-256"):
            initialize(self.program, INPUTS)

    def test_entry_inputs_have_defaults_and_are_frozen(self):
        raw = dict(INPUTS)
        state = initialize(self.program, raw)
        raw["material"] = "overwritten"
        self.assertEqual(state["inputs"], dict(INPUTS, format="text"))
        for wrong in (dict(raw, extra=True), dict(raw, material={"$type": "Ref<Draft>"}),
                      dict(raw, material=""), dict(raw, format="pdf")):
            with self.subTest(wrong=wrong), self.assertRaises(ExecutionError):
                initialize(self.program, wrong)

    def test_malformed_offline_model_and_plugin_results_cannot_be_previewed(self):
        for alias, output in [
            ("writer", {"title": "missing body"}),
            ("writer", {"title": "t", "body": ""}),
            ("word", {"media_type": "application/pdf", "data": "YQ=="}),
            ("word", {"media_type": self.program["types"]["Docx"]["file_media"], "data": "%%%"}),
        ]:
            with self.subTest(alias=alias, output=output):
                bindings = dict(self.bindings)
                bindings[alias] = OfflineBinding(bindings[alias].interface, "bad@1", lambda **kw: output)
                state = initialize(self.program, dict(INPUTS, format="docx"))
                with self.assertRaises(ExecutionError):
                    drive(self.program, state, bindings, "run1")
                self.assertIsNone(state["wait"])
                self.assertIsNone(state["result"])

    def test_nested_wait_resumes_at_the_stored_child_pc_and_returns_to_parent(self):
        # Move a wait into a subworkflow without changing the application's behavior.
        wait = self.source["workflows"]["report@3"]["nodes"]["wait_text"]
        self.source["workflows"]["preview@1"] = {
            "entry": "pause", "inputs": {"draft": "Ref<Draft>"}, "output": "Event<review>",
            "effects": {"allow": ["read.args", "wait.owner"]}, "nodes": {
                "pause": {"AWAIT": {"form": "review", "subject": {"type": "TextCandidate",
                           "source": "$in.draft", "payload": "$in.draft.body"}},
                           "next": {"to": "done", "args": {"event": "$event"}}},
                "done": {"params": {"event": "Event<review>"}, "RETURN": "$event"}}}
        del wait["AWAIT"]
        wait["CALL"] = {"target": "preview@1", "args": {"draft": "$draft"}}
        wait["next"]["args"]["event"] = "$out"
        self.program = compile_workflow(self.source)
        state = initialize(self.program, INPUTS)
        self.assertEqual(drive(self.program, state, self.bindings, "run2"), [])
        self.assertEqual([f["workflow"] for f in state["stack"]], ["report@3", "preview@1"])
        first_preview = deepcopy(state["wait"]["candidate"])
        restored = json.loads(json.dumps(state))
        self.confirm(restored)
        receipts = drive(self.program, restored, {}, "run2")
        self.assertEqual(restored["status"], "completed")
        self.assertEqual(restored["result"]["candidate"], first_preview)
        self.assertEqual(receipts, [restored["result"]])

    def test_changed_preview_bytes_cannot_be_returned_as_the_accepted_delivery(self):
        state = initialize(self.program, INPUTS)
        drive(self.program, state, self.bindings, "run1")
        state["wait"]["candidate"]["payload"] += " new"
        self.confirm(state)
        with self.assertRaisesRegex(ExecutionError, "preview"):
            drive(self.program, state, self.bindings, "run1")
        self.assertIsNone(state["result"])
