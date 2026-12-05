import unittest
from unittest.mock import patch

from orchpact.compiler import CompileError, compile_workflow
from orchpact.machine import ExecutionError, drive, initialize


class OrderedFileInputs(unittest.TestCase):
    def setUp(self):
        self.source = {
            "format": "orchpact.v1", "application": {"id": "files", "entry": "main@1"},
            "budget": {"payer": "instance.original_payer", "scope": "instance_and_descendants", "max_credits": 1},
            "resources": {}, "types": {"Files": {"files_media": ["application/pdf", "image/jpeg"]}}, "prompts": {},
            "workflows": {"main@1": {"inputs": {"files": "Files"}, "output": "Files", "entry": "done",
                                     "effects": {"allow": ["read.args"]}, "nodes": {"done": {"RETURN": "$in.files"}}}},
        }
        self.program = compile_workflow(self.source)
        self.pdf = {"media_type": "application/pdf", "data": "YQ=="}
        self.image = {"media_type": "image/jpeg", "data": "Yg=="}

    def test_list_order_is_frozen_and_returned(self):
        files = [self.image, self.pdf]
        state = initialize(self.program, {"files": files})
        files.reverse()
        drive(self.program, state, {}, "run")
        self.assertEqual(state["result"], [self.image, self.pdf])

    def test_rejects_invalid_lists_and_byte_limits(self):
        for files in (self.pdf, [], [self.pdf] * 33, [dict(self.pdf, media_type="image/png")],
                      [dict(self.pdf, data="%%%")], [dict(self.pdf, name="ignored")], [dict(self.pdf, data="")]):
            with self.subTest(files=files), self.assertRaises(ExecutionError):
                initialize(self.program, {"files": files})
        with patch("orchpact.machine.MAX_FILES_BYTES", 1), self.assertRaisesRegex(ExecutionError, "总大小"):
            initialize(self.program, {"files": [self.pdf, self.image]})

    def test_media_list_declarations_are_closed_and_nonempty(self):
        for invalid in ("image/png", [], ["image/svg+xml", "image/svg+xml"], ["image/*"]):
            self.source["types"]["Files"]["files_media"] = invalid
            with self.subTest(media=invalid), self.assertRaises(CompileError):
                compile_workflow(self.source)

    def test_model_only_accepts_ports_declared_as_images_or_text(self):
        self.source["resources"]["writer"] = {"kind": "core.text", "effects": ["model.writer"], "usage": "tokens"}
        self.source["types"]["Draft"] = {"record": {"text": "Text"}}
        self.source["prompts"]["read"] = "Describe the pages."
        self.source["workflows"]["main@1"].update({
            "entry": "read", "output": "Text", "effects": {"allow": ["read.args", "model.writer"]},
            "nodes": {"read": {"CALL": {"target": "writer", "args": {"pages": "$in.files"}, "prompt": "read",
                                        "result": {"type": "Draft", "store": "revision"}},
                               "next": {"to": "done", "args": {"text": "$out.text"}}},
                      "done": {"params": {"text": "Text"}, "RETURN": "$text"}},
        })
        for declaration in ({"files_media": ["image/jpeg", "image/png"]}, {"file_media": "image/png"}):
            self.source["types"]["Files"] = declaration
            compile_workflow(self.source)
        for declaration in ({"files_media": ["image/jpeg", "application/pdf"]}, {"file_media": "image/svg+xml"}):
            self.source["types"]["Files"] = declaration
            with self.subTest(declaration=declaration), self.assertRaises(CompileError):
                compile_workflow(self.source)
