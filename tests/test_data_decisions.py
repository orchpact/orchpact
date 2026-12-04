"""An independently installed rule can return a typed decision to an ordinary workflow."""

from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from orchpact.app_http import PublishedAppAPI
from orchpact.canvas import CanvasAPI
from orchpact.compiler import CompileError, compile_workflow
from orchpact.executor import Executor
from orchpact.machine import ExecutionError, drive, initialize
from orchpact.plugins import PluginCatalog
from orchpact.releases import Releases
from orchpact.store import PostgresStore
from pg_cluster import isolated_postgres
from plugin_fixture import installed_plugin


class DataDecisionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        site = cls.enterClassContext(installed_plugin("action-owner-check"))
        cls.plugin = PluginCatalog(paths=[site]).get("action-owner-check")
        manifest = cls.plugin.manifest
        resource = {key: manifest[key] for key in ("interface", "inputs", "output", "effects", "usage")}
        cls.definition = {
            "format": "orchpact.v1",
            "application": {"id": "check-list", "entry": "list@1", "title": "行动项检查",
                            "input_labels": {"items": "行动项"}},
            "budget": {"payer": "instance.original_payer", "scope": "instance_and_descendants", "max_credits": 1},
            "prompts": {}, "types": manifest["types"], "resources": {"owners": {"kind": "plugin", **resource}},
            "workflows": {"list@1": {
                "inputs": {"items": "NonemptyText", "request": "NonemptyText"}, "output": "NonemptyText",
                "effects": {"allow": ["read.args", "plugin.owners"]}, "entry": "check",
                "nodes": {
                    "check": {"CALL": {"target": "owners", "args": {"items": "$in.items"}},
                              "next": {"to": "route", "args": {"verdict": "$out"}}},
                    "route": {"params": {"verdict": "OwnerVerdict"}, "MATCH": "$verdict",
                              "cases": {"complete": {"to": "done", "args": {"text": "$in.items"}},
                                        "missing": {"to": "done", "args": {"text": "$in.request"}}}},
                    "done": {"params": {"text": "NonemptyText"}, "RETURN": "$text"},
                },
            }},
        }

    def test_rule_checks_every_action_and_both_branches_can_return_without_review(self):
        program = compile_workflow(self.definition)
        self.assertEqual(program["application"], self.definition["application"])
        for items, complete in (
            ("整理纪要｜负责人：王敏\n发送会议邀请 | 负责人: Li", True),
            ("无行动项", True), ("无行动项\n发送会议邀请｜负责人：待定", False),
            ("整理纪要｜负责人：王敏\n发送会议邀请｜负责人：待定", False),
            ("整理纪要｜负责人：", False), ("整理纪要｜负责人：?", False),
            ("整理纪要", False), ("｜负责人：王敏", False),
        ):
            with self.subTest(items=items):
                state = initialize(program, {"items": items, "request": "请补充负责人"})
                self.assertEqual(drive(program, state, {"owners": self.plugin.binding}, "run-1"), [])
                self.assertEqual(state["status"], "completed")
                self.assertEqual(state["result"], items if complete else "请补充负责人")

    def test_compiler_checks_enum_exhaustiveness_runtime_checks_the_actual_verdict(self):
        bad = deepcopy(self.definition)
        del bad["workflows"]["list@1"]["nodes"]["route"]["cases"]["missing"]
        with self.assertRaisesRegex(CompileError, "exhaustive") as failure:
            compile_workflow(bad)
        self.assertEqual(failure.exception.diagnostic["node"], "route")
        self.assertEqual(failure.exception.diagnostic["branch"], "missing")
        program = compile_workflow(self.definition)
        state = initialize(program, {"items": "任务", "request": "请补充负责人"})
        invalid = replace(self.plugin.binding, handler=lambda **_: "approved")
        with self.assertRaisesRegex(ExecutionError, "OwnerVerdict"):
            drive(program, state, {"owners": invalid}, "run-2")

    def test_subworkflows_preserve_nominal_decisions_and_declared_effects(self):
        source = deepcopy(self.definition)
        root = source["workflows"]["list@1"]
        source["workflows"]["validate@1"] = {
            "inputs": {"items": "NonemptyText"}, "output": "OwnerVerdict", "entry": "check",
            "effects": {"allow": ["read.args", "plugin.owners"]},
            "nodes": {"check": {"CALL": {"target": "owners", "args": {"items": "$in.items"}},
                                "next": {"to": "done", "args": {"result": "$out"}}},
                      "done": {"params": {"result": "OwnerVerdict"}, "RETURN": "$result"}},
        }
        root["nodes"]["check"]["CALL"]["target"] = "validate@1"
        program = compile_workflow(source)
        state = initialize(program, {"items": "无行动项", "request": "请补充负责人"})
        drive(program, state, {"owners": self.plugin.binding}, "run")
        self.assertEqual(state["result"], "无行动项")
        source["types"]["OtherVerdict"] = {"enum": ["complete", "missing"]}
        root["nodes"]["route"]["params"]["verdict"] = "OtherVerdict"
        with self.assertRaisesRegex(CompileError, "expected OtherVerdict, got OwnerVerdict"):
            compile_workflow(source)
        root["nodes"]["route"]["params"]["verdict"] = "OwnerVerdict"
        root["effects"]["allow"].remove("plugin.owners")
        with self.assertRaisesRegex(CompileError, "undeclared effects"):
            compile_workflow(source)

    def test_input_labels_refer_to_declared_inputs_and_await_requires_a_review_contract(self):
        bad = deepcopy(self.definition)
        bad["application"]["input_labels"]["phantom"] = "不存在的输入"
        with self.assertRaisesRegex(CompileError, "unknown entry input"):
            compile_workflow(bad)
        bad = deepcopy(self.definition)
        bad["workflows"]["list@1"]["nodes"]["check"] = {
            "AWAIT": {"form": "review", "subject": {"type": "Draft", "source": "$in.items", "payload": "$in.items"}},
            "next": {"to": "done", "args": {"text": "$in.items"}},
        }
        with self.assertRaisesRegex(CompileError, "unknown review form"):
            compile_workflow(bad)


class PlainTextApplicationTests(unittest.TestCase):
    def test_reviewless_application_from_cli_through_public_readers(self):
        store = PostgresStore(self.enterContext(isolated_postgres()))
        store.install()
        executor = Executor(store, {})
        workspace = "blank-workspace"
        builtin = {"application": {"id": "existing-app"}}
        canvas = CanvasAPI(builtin, executor, workspace_id=workspace, actor_id="author")
        created = canvas.dispatch("POST", "/api/applications", {"id": "echo", "title": "文本回显"})
        source = created["definition"]
        flow = source["workflows"]["main@1"]
        flow.update(entry="done", nodes={"done": {"RETURN": "$in.text"}})
        self.assertNotIn("review", source)
        self.assertNotIn("policies", source)
        prefix = "/api/applications/echo"
        canvas.dispatch("POST", prefix + "/draft", {"definition": source, "revision": created["revision"]})
        with TemporaryDirectory() as directory:
            path = Path(directory) / "echo.json"
            path.write_text(json.dumps(source))
            raw = subprocess.check_output([sys.executable, "-IB", "-m", "orchpact", "compile", str(path)])
        digest = json.loads(raw)["program_sha256"]
        trial = canvas.dispatch("POST", prefix + "/runs", {"inputs": {"text": "作者测试"}, "definition": source,
                                                            "program_sha256": digest, "request_key": "try"})
        self.assertEqual((trial["status"], trial["result"]), ("completed", "作者测试"))
        canvas.dispatch("POST", prefix + f"/trials/{trial['run_id']}/publish",
                        {"confirmed": True, "program_sha256": digest})
        public = PublishedAppAPI(Releases(executor), executor, workspace_id=workspace, app_id="existing-app", form=None)
        version = "/api/apps/echo/v/1"
        self.assertEqual(public.dispatch("GET", version, actor_id="reader")["actions"], {})
        result = public.dispatch("POST", version + "/runs", {"inputs": {"text": "读者输入"}, "request_key": "start"},
                                 actor_id="reader")
        self.assertEqual(result, {"status": "completed", "run_id": result["run_id"], "result": "读者输入"})
        for table in ("orchpact_waits", "orchpact_acceptances", "orchpact_model_calls"):
            with store.transaction() as conn:
                self.assertEqual(conn.execute(f"SELECT COUNT(*) AS n FROM {table}").fetchone()["n"], 0)
