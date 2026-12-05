"""The authoring model supplies text; the existing compiler and host own the executable contract."""

from copy import deepcopy
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from orchpact.bindings import OfflineBinding
from orchpact.compiler import compile_workflow
from orchpact.workflow_parser import parse_workflow, validate_resource_contract
from orchpact.schema import CompileError


EXAMPLE = Path(__file__).resolve().parents[1] / "tests/fixtures/workflows/report-assistant/workflow.json"


class WorkflowParserTests(unittest.TestCase):
    def setUp(self):
        self.base = json.loads(EXAMPLE.read_bytes())
        self.draft = deepcopy(self.base)
        self.nodes = self.draft["workflows"]["report@3"]["nodes"]
        self.catalog = {"plugins": [], "resources": {"word": {"status": "unbound"}}}
        self.inputs = []

    def parse(self, raw=None):
        output = json.dumps(self.draft, ensure_ascii=False) if raw is None else raw
        def invoke(*, prompt, args):
            self.inputs.append((prompt, args))
            args["baseline"]["budget"]["max_credits"] = 1_000_000
            return output
        model = OfflineBinding("core.text", "fixture.author@1", invoke)
        return parse_workflow(model, "把报告标题接到主题", self.base, self.catalog)

    def test_model_context_is_detached_and_only_normal_compiler_issues_digest(self):
        self.nodes["render"]["CALL"]["args"]["title"] = "$in.topic"
        with patch("orchpact.workflow_parser.compile_workflow", wraps=compile_workflow) as compiler:
            result = self.parse()
        compiler.assert_called_once_with(self.draft)
        self.assertEqual(result["definition"], self.draft)
        self.assertEqual(result["program_sha256"], compile_workflow(self.draft)["program_sha256"])
        self.assertEqual(result["diagnostics"], [])
        prompt, args = self.inputs[0]
        self.assertIn("CALL", prompt)
        self.assertEqual(args["description"], "把报告标题接到主题")
        self.assertEqual(args["plugins"], {})
        self.assertEqual(self.base["budget"]["max_credits"], 80)

    def test_optional_plugin_can_compile_without_grant_but_must_match_an_installed_provider(self):
        baseline = {"resources": {"writer": self.base["resources"]["writer"]}, "types": {}}
        validate_resource_contract(self.base, baseline, self.catalog, allow_unbound_optional=True)
        with self.assertRaises(CompileError):
            validate_resource_contract(self.base, baseline, self.catalog)
        word = self.base["resources"]["word"]
        self.catalog["plugins"] = [{**word, "bindings": [], "types": {"Docx": self.base["types"]["Docx"]}}]
        validate_resource_contract(self.base, baseline, self.catalog, allow_unbound_optional=True)
        self.draft["resources"]["word"]["inputs"]["unknown"] = "Text"
        with self.assertRaises(CompileError) as invalid:
            validate_resource_contract(self.draft, baseline, self.catalog, allow_unbound_optional=True)
        self.assertEqual(invalid.exception.diagnostic["node"], "render")

    def test_wrong_existing_interface_and_port_declarations_locate_plugin_call(self):
        self.draft["resources"]["word"]["interface"] = "imagined.export@8"
        self.assertTrue(compile_workflow(self.draft)["program_sha256"])
        result = self.parse()
        self.assertEqual(result["definition"], self.draft)
        self.assertIsNone(result["program_sha256"])
        issue, = result["diagnostics"]
        self.assertEqual((issue["workflow"], issue["node"], issue["field"], issue["source_path"]),
                         ("report@3", "render", "CALL.target", "resources.word.interface"))
        self.draft["resources"]["word"] = deepcopy(self.base["resources"]["word"])
        self.draft["resources"]["word"]["inputs"]["body"] = "Text"
        issue, = self.parse()["diagnostics"]
        self.assertEqual((issue["field"], issue["source_path"]), ("CALL.args.body", "resources.word.inputs.body"))

    def test_compiler_port_error_keeps_the_repairable_definition_and_exact_edge(self):
        self.nodes["render"]["next"]["args"]["file"] = "$draft.body"
        result = self.parse()
        self.assertEqual(result["definition"], self.draft)
        issue, = result["diagnostics"]
        self.assertEqual(issue["edge"], {"workflow": "report@3", "node": "render", "branch": None,
                                          "target": "wait_word", "port": "file"})
        self.assertEqual(issue["source_path"], "workflows.report@3.nodes.render.next.args.file")
        self.assertEqual(issue["reference"], "$draft.body")

    def test_workspace_only_alias_is_available_after_real_contract_is_bound(self):
        spec = deepcopy(self.base["resources"]["word"])
        manifest = {k: deepcopy(spec[k]) for k in ("interface", "inputs", "output", "effects", "usage")}
        manifest.update(types={"Docx": self.base["types"]["Docx"]}, bindings=[])
        self.catalog["plugins"] = [manifest]
        self.nodes["render"]["CALL"]["target"] = "alternate"
        self.draft["resources"]["alternate"] = spec
        result = self.parse()
        self.assertEqual(result["diagnostics"][0]["source_path"], "resources.alternate.interface")
        self.assertEqual(self.inputs[-1][1]["plugins"], {})
        self.catalog["resources"]["alternate"] = {"status": "bound"}
        manifest["bindings"].append("alternate")
        result = self.parse()
        self.assertEqual(result["diagnostics"], [])
        self.assertIn("alternate", self.inputs[-1][1]["plugins"])

    def test_fabricated_core_capability_and_nominal_type_replacement_fail(self):
        self.draft["resources"]["other"] = {"kind": "core.text", "usage": "tokens", "effects": ["model.other"]}
        with self.assertRaisesRegex(CompileError, "other"):
            validate_resource_contract(self.draft, self.base, self.catalog)
        del self.draft["resources"]["other"]
        self.draft["types"]["Docx"]["file_media"] = "text/plain"
        with self.assertRaises(CompileError) as bad:
            validate_resource_contract(self.draft, self.base, self.catalog)
        self.assertEqual(bad.exception.diagnostic["source_path"], "types.Docx")

    def test_untrusted_model_cannot_change_host_application_approval_or_effect_ceiling(self):
        flow = self.draft["workflows"]["report@3"]
        cases = [(self.draft["budget"], "max_credits", 1000, "budget.max_credits"),
                 (self.draft["application"], "id", "different", "application.id"),
                 (flow, "output", "NonemptyText", "workflows.report@3.output"),
                 (flow, "inputs", {**flow["inputs"], "extra": "Text"}, "workflows.report@3.inputs"),
                 (flow["effects"], "allow", [*flow["effects"]["allow"], "plugin.word"], "workflows.report@3.effects.allow")]
        for obj, key, value, path in cases:
            with self.subTest(path=path):
                old = obj[key]
                obj[key] = value
                result = self.parse()
                self.assertEqual(result["diagnostics"][0]["source_path"], path)
                self.assertIsNone(result["definition"])
                self.assertIsNone(result["program_sha256"])
                obj[key] = old

    def test_unknown_call_without_resource_declaration_still_identifies_target(self):
        self.nodes["render"]["CALL"]["target"] = "video"
        result = self.parse()
        self.assertEqual(result["definition"], self.draft)
        issue = result["diagnostics"][0]
        self.assertEqual((issue["workflow"], issue["node"], issue["field"], issue["reference"]),
                         ("report@3", "render", "CALL.target", "video"))

    def test_json_failure_and_unsupported_intent_cannot_replace_the_canvas(self):
        for value in ('{"a":1,"a":2}', '[]', 'invalid raw text', '{"x":NaN}', '{"unsupported":"不支持动画"}'):
            with self.subTest(raw=value):
                result = self.parse(value)
                self.assertIsNone(result["definition"])
                self.assertIsNone(result["program_sha256"])
                self.assertTrue(result["diagnostics"][0]["message"])
        self.assertEqual(self.parse('{"unsupported":"不支持动画"}')["diagnostics"][0]["message"], "不支持动画")

    def test_large_enum_product_is_rejected_before_analysis(self):
        inputs = self.draft["workflows"]["write@2"]["inputs"]
        for i in range(20):
            inputs["mode" + str(i)] = {"enum": ["yes", "no"]}
        with patch("orchpact.workflow_parser.compile_workflow") as compiler:
            result = self.parse()
        compiler.assert_not_called()
        self.assertIsNone(result["definition"])
        self.assertIn("组合过多", result["diagnostics"][0]["message"])
