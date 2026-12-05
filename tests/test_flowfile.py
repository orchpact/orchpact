"""Portable workflow files must preserve an editable program and its execution contract."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from orchpact.compiler import compile_workflow
from orchpact.flowfile_reader import parse
from orchpact.flowfile_writer import render


ROOT = Path(__file__).resolve().parents[1]


def source_for(app):
    return json.loads((ROOT / "tests/fixtures/workflows" / app / "workflow.json").read_text(encoding="utf-8"))


ECHO = """orchflow 1
# An application written by hand, with no model or plugins.
app echo { entry = main@1 }
budget { payer = instance.original_payer scope = instance_and_descendants max_credits = 1 }
flow main@1 {
  inputs = { message = NonemptyText }
  output = NonemptyText
  effects = { allow = [read.args] }
  entry = echo
  node echo { RETURN $in.message } # Entry reads the field directly.
}
"""


class WorkflowFileTests(unittest.TestCase):
    def test_file_preserves_both_entire_sources_and_compiled_programs(self):
        with patch("orchpact.plugins.PluginCatalog._entries", side_effect=AssertionError("Consulted installed plugins")):
            for app in ("report-assistant", "meeting-actions"):
                with self.subTest(app=app):
                    source = source_for(app)
                    original = compile_workflow(source)
                    document = render(source)
                    example = ROOT / "tests/fixtures/workflows" / app / (app + ".orchflow")
                    self.assertEqual(example.read_bytes(), document.encode("utf-8"))
                    restored = parse(document)
                    self.assertEqual(restored, source)
                    self.assertEqual(render(restored), document)
                    reordered = json.loads(json.dumps(source, sort_keys=True))
                    self.assertEqual(render(reordered), document)
                    self.assertEqual(compile_workflow(restored), original)

    def test_report_subflows_format_requirements_and_confirmation(self):
        program = compile_workflow(parse(render(source_for("report-assistant"))))
        by_node = {(row["workflow"], row["node"]): row for row in program["instructions"]}
        for caller, callee, first in [("start", "write@2", "compose"), ("rewrite", "revise@2", "edit")]:
            self.assertEqual(by_node["report@3", caller]["callee_pc"], by_node[callee, first]["pc"])
        formats = {part["inputs"]["format"]: part for part in program["partitions"]["report@3"]}
        self.assertIn("word", formats["docx"]["required_resources"])
        self.assertNotIn("word", formats["text"]["required_resources"])
        self.assertEqual(formats["docx"]["output"], "Accepted<WordCandidate>")
        self.assertEqual(formats["text"]["output"], "Accepted<TextCandidate>")
        self.assertEqual(program["review"]["actions"]["confirm"]["via"], ["explicit_confirmation"])

    def test_meeting_loop_forwards_exact_draft_event_and_revision(self):
        definition = parse(render(source_for("meeting-actions")))
        nodes = definition["workflows"]["main@1"]["nodes"]
        self.assertEqual(nodes["check_match"]["cases"]["complete"],
                         {"to": "result", "args": {"value": "$source.items"}})
        self.assertEqual(nodes["check_match"]["cases"]["missing"],
                         {"to": "revision", "args": {"source": "$source"}})
        self.assertEqual(nodes["revision"]["AWAIT"]["subject"]["source"], "$source")
        self.assertEqual(nodes["revision_edit"]["CALL"]["result"]["derived_from"], "$event.subject.source")
        self.assertEqual(nodes["revision_edit"]["next"], {"to": "check", "args": {"source": "$out"}})
        self.assertEqual(definition["review"]["bind"],
                         ["instance_id", "wait_id", "candidate_id", "source_revision", "payload_sha256"])

    def test_handwritten_file_and_comments(self):
        for text in (ECHO, ECHO.replace("\n", "\r\n")):
            source = parse(text)
            self.assertEqual(source["application"], {"id": "echo", "entry": "main@1"})
            self.assertEqual(source["workflows"]["main@1"]["nodes"], {"echo": {"RETURN": "$in.message"}})
            self.assertEqual([row["op"] for row in compile_workflow(source)["instructions"]], ["RETURN"])

    def test_prompt_string_is_literal_and_byte_significant(self):
        source = source_for("meeting-actions")
        literal = '  # 原样保留\r\n\t"引号" \\路径 # 不是注释\n$event -> { }  😀e\u0301\n  '
        source["prompts"]["extract"] = literal
        self.assertEqual(parse(render(source))["prompts"]["extract"], literal)

    def test_multiline_raw_prompt_preserves_comments_indentation_and_newlines(self):
        for newline in ("\n", "\r\n", "\r"):
            with self.subTest(newline=newline):
                literal = newline.join(["", "# 表头", "    跨行路径 \\n", "  缩进及末尾空白  ", ""])
                document = ECHO + 'prompt instructions = """' + literal + '"""\n'
                source = parse(document)
                self.assertEqual(source["prompts"]["instructions"], literal)
                self.assertEqual(parse(render(source)), source)

    def test_multiline_prompts_with_quotes_roundtrip_without_terminating_early(self):
        for content in ['为代码保留\n"""原始分隔符"""', '术语\n结尾的引号"', '术语\n结尾的引号""']:
            with self.subTest(content=content):
                source = source_for("meeting-actions")
                source["prompts"]["extract"] = content
                document = render(source)
                self.assertEqual(parse(document)["prompts"]["extract"], content)
                if '"""' in content:
                    self.assertIn(json.dumps(content, ensure_ascii=False), document)

    def test_file_size_is_bounded_in_utf8_bytes_and_nested_input_is_bounded(self):
        limit = 2 * 1024 * 1024
        prefix = ECHO + "#"
        count, remaining = divmod(limit - len(prefix.encode("utf-8")), 3)
        full = prefix + "会" * count + "a" * remaining
        self.assertEqual(len(full.encode("utf-8")), limit)
        self.assertEqual(parse(full)["application"]["id"], "echo")
        with self.assertRaisesRegex(ValueError, "bytes|MiB"):
            parse(full + "x")
        depth = 70
        with self.assertRaisesRegex(ValueError, "depth|nest"):
            parse(ECHO + "type Deep { nested = " + "[" * depth + "1" + "]" * depth + " }")

    def test_syntax_error_has_file_coordinates(self):
        with self.assertRaises(ValueError) as caught:
            parse("orchflow 1\n  !\n")
        self.assertEqual((caught.exception.line, caught.exception.column), (2, 3))
        self.assertIn("line 2, column 3", str(caught.exception))

    def test_version_unknown_keywords_and_duplicates_are_rejected(self):
        invalid = {
            "future format": ECHO.replace("orchflow 1", "orchflow 99"),
            "top-level keyword": ECHO + "launch remote {}\n",
            "unknown instruction": ECHO.replace("RETURN $in.message", "EXEC $in.message"),
            "duplicate application": ECHO + "app echo { entry = main@1 }\n",
            "duplicate prompt": ECHO + 'prompt extract = "a"\nprompt extract = "b"\n',
            "duplicate node": ECHO.replace("node echo {", "node echo { RETURN $in.message }\n  node echo {"),
            "duplicate property": ECHO.replace("message = NonemptyText", "message = Text message = NonemptyText"),
        }
        for reason, document in invalid.items():
            with self.subTest(reason=reason), self.assertRaises(ValueError):
                parse(document)


class WorkflowFileCLITests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def cli(self, *args):
        return subprocess.run(
            [sys.executable, "-m", "orchpact", *args], cwd=self.root, capture_output=True,
            text=True, encoding="utf-8", timeout=20,
            env=dict(os.environ, PYTHONPATH=str(ROOT / "src"), PYTHONDONTWRITEBYTECODE="1"),
        )

    def test_export_import_compile_and_refuse_existing_destinations(self):
        original = ROOT / "tests/fixtures/workflows/meeting-actions/workflow.json"
        flowfile = self.root / "会议.orchflow"
        restored = self.root / "会议.json"
        exported = self.cli("export", original, "-o", flowfile)
        self.assertEqual(exported.returncode, 0, exported.stderr)
        imported = self.cli("import", flowfile, "-o", restored)
        self.assertEqual(imported.returncode, 0, imported.stderr)
        source = source_for("meeting-actions")
        self.assertEqual(json.loads(restored.read_text(encoding="utf-8")), source)
        compiled = self.cli("compile", flowfile)
        self.assertEqual(compiled.returncode, 0, compiled.stderr)
        self.assertEqual(json.loads(compiled.stdout), compile_workflow(source))

        for command, input_path, suffix in [("export", original, ".orchflow"), ("import", flowfile, ".json")]:
            with self.subTest(command=command):
                existing = self.root / ("existing" + suffix)
                existing.write_bytes(b"previous content")
                refused = self.cli(command, input_path, "-o", existing)
                self.assertNotEqual(refused.returncode, 0)
                self.assertTrue(refused.stderr.strip())
                self.assertEqual(existing.read_bytes(), b"previous content")

    def test_parse_and_compile_failures_do_not_emit_output(self):
        malformed = self.root / "invalid.orchflow"
        malformed.write_text("orchflow 1\n  !\n", encoding="utf-8")
        destination = self.root / "destination.json"
        for args in [("import", malformed, "-o", destination), ("compile", malformed)]:
            result = self.cli(*args)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(result.stdout, "")
            self.assertIn("line 2, column 3", result.stderr)
            self.assertFalse(destination.exists())
        invalid = self.root / "invalid.json"
        invalid.write_text('{"format":"orchpact.v1","format":"orchpact.v1"}', encoding="utf-8")
        export_path = self.root / "export.orchflow"
        result = self.cli("export", invalid, "-o", export_path)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")
        self.assertFalse(export_path.exists())

    def test_well_formed_file_with_invalid_input_connection_cannot_be_imported(self):
        document = self.root / "unwired.orchflow"
        document.write_text(ECHO.replace("RETURN $in.message", "RETURN $in.missing"), encoding="utf-8")
        destination = self.root / "unwired.json"
        result = self.cli("import", document, "-o", destination)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("missing", result.stderr)
        self.assertFalse(destination.exists())
