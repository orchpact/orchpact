"""Source coordinates consumed by the canvas for invalid edges and bindings."""

import json
from pathlib import Path
import unittest

from orchpact.compiler import CompileError, compile_workflow


EXAMPLE = Path(__file__).resolve().parents[1] / "tests/fixtures/workflows/report-assistant/workflow.json"


class CanvasDiagnosticTests(unittest.TestCase):
    def setUp(self):
        self.source = json.loads(EXAMPLE.read_bytes())
        self.nodes = self.source["workflows"]["report@3"]["nodes"]

    def failure(self):
        with self.assertRaises(CompileError) as raised:
            compile_workflow(self.source)
        diagnostic = raised.exception.diagnostic
        self.assertEqual(diagnostic["message"], str(raised.exception))
        self.assertEqual(diagnostic, json.loads(json.dumps(diagnostic)))
        return diagnostic

    def test_return_mismatch_points_back_to_format_branch_at_editable_source(self):
        self.nodes["choose"]["cases"]["docx"]["to"] = "wait_text"
        diagnostic = self.failure()
        self.assertEqual(diagnostic["node"], "done")
        self.assertEqual(diagnostic["edge"], {
            "workflow": "report@3", "node": "choose", "branch": "docx", "target": "wait_text",
        })
        self.assertIn(diagnostic["edge"], diagnostic["path"])
        self.assertEqual(diagnostic["partition"], {"format": "docx"})
        self.assertEqual(diagnostic["actual"], "Accepted<TextCandidate>")
        self.assertEqual(diagnostic["expected"], "Accepted<WordCandidate>")

    def test_type_and_reference_errors_identify_one_mapping_of_multi_input_edge(self):
        for ref in ["$draft.body", "$missing", "invalid expression"]:
            with self.subTest(ref=ref):
                self.nodes["render"]["next"]["args"]["file"] = ref
                diagnostic = self.failure()
                self.assertEqual(diagnostic["edge"], {
                    "workflow": "report@3", "node": "render", "branch": None, "target": "wait_word", "port": "file",
                })
                self.assertEqual(diagnostic["reference"], ref)

    def test_plugin_argument_errors_select_the_affected_plugin_input(self):
        for ref in ["$draft", "$draft.absent", "not a reference"]:
            with self.subTest(ref=ref):
                self.nodes["render"]["CALL"]["args"]["title"] = ref
                diagnostic = self.failure()
                self.assertEqual((diagnostic["workflow"], diagnostic["node"]), ("report@3", "render"))
                self.assertEqual((diagnostic["field"], diagnostic["reference"]), ("CALL.args.title", ref))
                self.assertNotIn("edge", diagnostic)

    def test_child_binding_error_remains_addressable_after_call_path_annotation(self):
        self.source["workflows"]["revise@2"]["nodes"]["edit"]["CALL"]["args"]["title"] = "$in.missing"
        diagnostic = self.failure()
        self.assertEqual((diagnostic["workflow"], diagnostic["node"], diagnostic["field"]),
                         ("revise@2", "edit", "CALL.args.title"))
        self.assertIn("report@3/rewrite", diagnostic["message"])

    def test_unguarded_cycle_returns_its_branch_edge(self):
        self.nodes["choose"]["cases"]["docx"]["to"] = "choose"
        diagnostic = self.failure()
        self.assertEqual(diagnostic["edge"], {
            "workflow": "report@3", "node": "choose", "branch": "docx", "target": "choose",
        })

    def test_missing_edge_target_and_missing_port_are_located_before_flow_analysis(self):
        del self.nodes["render"]["next"]["args"]["draft"]
        self.assertEqual(self.failure()["edge"]["port"], "draft")
        self.nodes["choose"]["cases"]["docx"]["to"] = "missing"
        self.assertEqual(self.failure()["edge"], {
            "workflow": "report@3", "node": "choose", "branch": "docx", "target": "missing",
        })

    def test_missing_match_case_has_an_address_even_without_a_target(self):
        del self.nodes["choose"]["cases"]["docx"]
        self.assertEqual(self.failure()["edge"], {
            "workflow": "report@3", "node": "choose", "branch": "docx", "target": None,
        })

    def test_text_branch_cannot_connect_to_a_word_only_effect(self):
        self.nodes["choose"]["cases"]["text"]["to"] = "render"
        diagnostic = self.failure()
        self.assertEqual(diagnostic["edge"]["branch"], "text")
        self.assertEqual(diagnostic["edge"]["target"], "render")
        self.assertIn("plugin.word", diagnostic["effects"])
