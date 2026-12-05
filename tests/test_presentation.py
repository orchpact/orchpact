"""A renderer may interpret closed display metadata without altering the instruction table."""
from copy import deepcopy
import unittest

from orchpact.applications import _blank_definition
from orchpact.compiler import CompileError, compile_workflow
from orchpact.flowfile_reader import parse
from orchpact.flowfile_writer import render


def source():
    workflow = _blank_definition({"id": "intake", "title": "Intake"})
    workflow["workflows"]["main@1"].update(entry="done", nodes={"done": {"RETURN": "$in.text"}})
    return workflow


class PresentationTests(unittest.TestCase):
    def test_display_properties_roundtrip_without_affecting_ir_or_adding_resources(self):
        plain = source()
        self.assertEqual(plain["resources"], {})
        styled = deepcopy(plain)
        styled["presentation"] = {"version": 1, "theme": "contrast", "layout": "columns", "fields": {"text": "line"}}
        self.assertEqual(parse(render(styled)), styled)
        self.assertEqual(compile_workflow(plain), compile_workflow(styled))

    def test_invalid_view_metadata_is_located(self):
        for key, value, path in (("version", True, "presentation.version"), ("layout", "javascript:", "presentation.layout"),
                                 ("fields", {"missing": "line"}, "presentation.fields.missing"),
                                 ("actor", "reviewer", "presentation")):
            with self.subTest(key=key):
                item = source()
                item["presentation"] = {"version": 1, key: value}
                with self.assertRaises(CompileError) as problem:
                    compile_workflow(item)
                self.assertEqual(problem.exception.diagnostic["source_path"], path)
