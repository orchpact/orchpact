"""Exercise the CLI and data passed over a compiled subworkflow boundary."""

import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from orchpact.compiler import CompileError, compile_workflow


EXAMPLE = Path(__file__).resolve().parents[1] / "tests/fixtures/workflows/report-assistant/workflow.json"


class CompilationTests(unittest.TestCase):
    def setUp(self):
        self.source = json.loads(EXAMPLE.read_bytes())

    def test_cli_and_library_emit_same_program_despite_object_key_order(self):
        result = subprocess.run([sys.executable, "-IB", "-m", "orchpact", "compile", str(EXAMPLE)],
                                capture_output=True, check=True)
        reordered = json.loads(json.dumps(self.source, sort_keys=True))
        self.assertEqual(json.loads(result.stdout), compile_workflow(reordered))

    def test_cli_rejects_an_ambiguous_duplicate_without_emitting_a_program(self):
        with TemporaryDirectory() as directory:
            source = Path(directory) / "invalid.json"
            source.write_text('{"format":"old","format":"orchpact.v1"}', encoding="utf-8")
            result = subprocess.run([sys.executable, "-IB", "-m", "orchpact", "compile", str(source)],
                                    capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, b"")
        self.assertIn(b"duplicate JSON key: format", result.stderr)

    def test_compiler_checks_analysis_budget_before_linking_or_expanding_partitions(self):
        flow = self.source["workflows"]["report@3"]
        for field, additions, path in (
                ("nodes", {f"extra_{i}": {"RETURN": "$in.topic"} for i in range(512)}, ".nodes"),
                ("inputs", {f"switch_{i}": {"enum": ["yes", "no"]} for i in range(15)}, "")):
            with self.subTest(field=field):
                original = flow[field]
                flow[field] = {**original, **additions}
                with patch("orchpact.compiler.link") as link, self.assertRaises(CompileError) as failure:
                    compile_workflow(self.source)
                self.assertEqual(failure.exception.diagnostic["code"], "analysis_limit")
                self.assertEqual(failure.exception.diagnostic["source_path"], "workflows.report@3" + path)
                link.assert_not_called()
                flow[field] = original

    def test_entry_record_cycles_fail_before_form_or_runtime_creation(self):
        self.source["types"]["Recursive"] = {"record": {"child": "Recursive"}}
        self.source["workflows"]["report@3"]["inputs"]["extra"] = "Recursive"
        with self.assertRaises(CompileError) as failure:
            compile_workflow(self.source)
        self.assertEqual(failure.exception.diagnostic["code"], "recursive_input_type")
        self.assertEqual(failure.exception.diagnostic["source_path"], "workflows.report@3.inputs")

    def test_wait_in_child_returns_the_exact_event_to_its_caller(self):
        flows = self.source["workflows"]
        root = flows["report@3"]["nodes"]
        flows["preview@1"] = {
            "inputs": {"draft": "Ref<Draft>"}, "output": "Event<review>",
            "effects": {"allow": ["read.args", "wait.owner"]}, "entry": "wait",
            "nodes": {
                "wait": {"AWAIT": {"form": "review", "subject": {
                    "type": "TextCandidate", "source": "$in.draft", "payload": "$in.draft.body"}},
                    "next": {"to": "done", "args": {"result": "$event"}}},
                "done": {"params": {"result": "Event<review>"}, "RETURN": "$result"},
            },
        }
        row = root["wait_text"]
        del row["AWAIT"]
        row["CALL"] = {"target": "preview@1", "args": {"draft": "$draft"}}
        row["next"]["args"]["event"] = "$out"
        self.assertEqual(compile_workflow(self.source)["partitions"]["preview@1"][0]["returns"], ["Event<review>"])

    def test_candidate_tag_match_keeps_the_requested_format(self):
        nodes = self.source["workflows"]["report@3"]["nodes"]
        nodes["accept"]["next"] = {"to": "route_tag", "args": {"event": "$event", "result": "$accepted"}}
        nodes["route_tag"] = {
            "params": {"event": "Event<review.confirm>", "result": nodes["done"]["params"]["result"]},
            "MATCH": "$event.subject.tag",
            "cases": {tag: {"to": "done", "args": {"result": "$result"}} for tag in ("docx", "text")},
        }
        compile_workflow(self.source)
        del nodes["route_tag"]["cases"]["docx"]
        with self.assertRaisesRegex(CompileError, "exhaustive"):
            compile_workflow(self.source)

    def test_child_effect_diagnostic_links_back_to_the_calling_node(self):
        self.source["workflows"]["revise@2"]["effects"]["allow"].remove("model.writer")
        with self.assertRaisesRegex(CompileError, r"report@3/rewrite.*revise@2.*edit.*model.writer"):
            compile_workflow(self.source)
