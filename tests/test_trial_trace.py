"""Compare durable trial history against actual local model messages and replies."""

from copy import deepcopy
import json
from pathlib import Path
from runpy import run_path
import unittest
from unittest.mock import patch

from orchpact.canvas import CanvasAPI
from orchpact.executor import ExecutionError
from legacy_host import LegacyExecutor as Executor
from orchpact.store import PostgresStore
from pg_cluster import isolated_postgres
from workspace_model_fixture import report_model


EXAMPLE = Path(__file__).resolve().parents[1] / "tests/fixtures/workflows/report-assistant"
INPUTS = {"topic": "样本分析", "material": "收到了三份问卷。", "format": "text"}
OUTLINE = "  一、观察到的问题\n二、证据与待核实的结论\n"


class TrialTraceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dsn = cls.enterClassContext(isolated_postgres(legacy_metering=True))
        PostgresStore(cls.dsn).install()

    def setUp(self):
        self.remote = self.enterContext(report_model())
        self.remote.outline_text = OUTLINE
        self.canvas = self.service()
        proposal = self.canvas.dispatch("POST", "/api/parse", {
            "description": "先列提纲，再按提纲写报告", "definition": self.canvas.definition,
        })
        self.assertEqual(proposal["diagnostics"], [])
        self.definition = proposal["definition"]
        self.program = proposal["program_sha256"]
        self.command = {"inputs": INPUTS, "definition": self.definition, "program_sha256": self.program,
                        "request_key": "trial"}

    def service(self):
        source = json.loads((EXAMPLE / "workflow.json").read_bytes())
        writer = run_path(str(EXAMPLE / "offline_bindings.py"))["offline_bindings"]()
        author = run_path(str(EXAMPLE / "author_model.py"))["offline_author_model"]()
        return CanvasAPI(source, Executor(PostgresStore(self.dsn), writer), workspace_id=self.id(),
                         actor_id="editor", author_model=author)

    def action(self, path, view, note=None, key="confirm"):
        route = path + ("/confirm" if note is None else "/actions")
        payload = {"kind": "confirm" if note is None else "revise", "binding": view["binding"],
                   "fields": {} if note is None else {"note": note}, "request_key": key}
        result = self.canvas.dispatch("POST", route, payload)
        self.assertEqual(self.canvas.dispatch("POST", route, payload), result)
        return result

    def trace(self, base, flow, node):
        record = self.canvas.dispatch("GET", f"{base}/trace/{flow}/{node}")
        self.assertEqual(record["run_id"], base.rsplit("/", 1)[1])
        self.assertEqual(record["program_sha256"], self.program)
        self.assertEqual((record["workflow"], record["node"]), (flow, node))
        return record["calls"]

    def test_wire_messages_replies_and_outline_port_remain_readable_after_restart(self):
        self.canvas.dispatch("POST", "/api/model", {"endpoint": self.remote.endpoint, "model": "loopback"})
        initial = self.canvas.dispatch("POST", "/api/runs", self.command)
        self.assertEqual(initial, self.canvas.dispatch("POST", "/api/runs", self.command))
        base = "/api/runs/" + initial["run_id"]
        initial_outline = self.trace(base, "write@2", "outline")
        initial_draft = self.trace(base, "write@2", "compose")
        self.assertEqual(self.trace(base, "revise@2", "edit"), [])
        second = self.action(base, initial, note="补充限制", key="edit-1")
        third = self.action(base, second, note="列明核实日期", key="edit-2")
        delivered = self.action(base, third)
        self.assertEqual(delivered["status"], "completed")
        self.assertEqual(delivered["candidate"], third["candidate"])
        self.assertEqual(len(self.remote.messages), 4)

        # Use a fresh executor and store. Each GET is scoped to one node in the frozen program.
        self.canvas = self.service()
        self.assertEqual(self.trace(base, "write@2", "outline"), initial_outline)
        self.assertEqual(self.trace(base, "write@2", "compose"), initial_draft)
        edits = self.trace(base, "revise@2", "edit")
        self.assertEqual(len(edits), 2)
        self.assertLess(edits[0]["sequence"], edits[1]["sequence"])
        outline, = initial_outline
        draft, = initial_draft
        self.assertEqual(outline["raw_response"], OUTLINE)
        self.assertEqual(outline["output"], {"points": OUTLINE})
        self.assertEqual(draft["inputs"]["outline"], outline["output"]["points"])
        self.assertEqual(edits[0]["inputs"]["body"], initial["candidate"]["payload"])
        self.assertEqual(edits[1]["inputs"]["body"], second["candidate"]["payload"])
        self.assertEqual([c["inputs"]["note"] for c in edits], ["补充限制", "列明核实日期"])
        for call, messages, observed in zip([outline, draft, *edits], self.remote.messages, self.remote.calls, strict=True):
            self.assertEqual(call["source"], "workspace_model")
            self.assertEqual(call["status"], "succeeded")
            self.assertEqual(call["messages"], messages)
            self.assertEqual(call["prompt"], messages[0]["content"])
            self.assertEqual(call["inputs"], json.loads(messages[1]["content"]))
            self.assertEqual(call["raw_response"], observed[3])
            if observed[0] != "outline":
                self.assertEqual(call["output"], json.loads(observed[3]))
        self.assertEqual(self.trace(base, "revise@2", "edit"), edits)
        self.assertEqual(len(self.remote.messages), 4)
        self.assertEqual(self.canvas.dispatch("GET", "/api/releases")["releases"], [])

    def test_offline_model_shows_the_business_prompt_and_actual_local_result(self):
        preview = self.canvas.dispatch("POST", "/api/runs", self.command)
        base = "/api/runs/" + preview["run_id"]
        delivered = self.action(base, preview)
        outline, = self.trace(base, "write@2", "outline")
        draft, = self.trace(base, "write@2", "compose")
        for node, call in (("outline", outline), ("compose", draft)):
            ref = self.definition["workflows"]["write@2"]["nodes"][node]["CALL"]["prompt"]
            self.assertEqual(call["source"], "offline")
            self.assertEqual(call["prompt"], self.definition["prompts"][ref])
            self.assertIsNone(call["raw_response"])
            self.assertIsNone(call["messages"])
        self.assertEqual(outline["output"]["points"], draft["inputs"]["outline"])
        self.assertEqual(draft["output"], delivered["candidate"]["source"]["value"])
        self.assertEqual(self.trace(base, "write@2", "outline"), [outline])
        self.assertEqual(self.remote.messages, [])

    def test_compare_two_prompts_and_publish_the_selected_one_against_actual_wire_calls(self):
        self.canvas.dispatch("POST", "/api/model", {"endpoint": self.remote.endpoint, "model": "loopback"})
        before = self.canvas.dispatch("POST", "/api/runs", self.command)
        first_id = before["run_id"]

        def draft(run_id):
            result = self.canvas.dispatch("GET", f"/api/runs/{run_id}/trace/write@2/compose")
            call, = result["calls"]
            return call

        first = draft(first_id)
        edited = deepcopy(self.definition)
        prompt_ref = edited["workflows"]["write@2"]["nodes"]["compose"]["CALL"]["prompt"]
        edited["prompts"][prompt_ref] += "\n将正文首行写成「证据摘要」。"
        digest = self.canvas.dispatch("POST", "/api/compile", {"definition": edited})["program_sha256"]
        self.assertNotEqual(digest, self.program)
        reused = self.canvas.dispatch("GET", f"/api/trials/{first_id}/inputs")["inputs"]
        self.assertEqual(reused, INPUTS)
        after = self.canvas.dispatch("POST", "/api/runs", {"definition": edited, "inputs": reused,
                                      "program_sha256": digest, "request_key": "second-trial"})
        second_id = after["run_id"]
        self.assertNotEqual(first_id, second_id)
        self.canvas = self.service()
        second = draft(second_id)
        self.assertEqual(first["inputs"], second["inputs"])
        self.assertNotEqual(first["prompt"], second["prompt"])
        self.assertEqual(second["output"]["body"], "证据摘要\n" + first["output"]["body"])
        for call, wire_index in ((first, 1), (second, 3)):
            messages = self.remote.messages[wire_index]
            self.assertEqual(call["messages"], messages)
            self.assertEqual(call["prompt"], messages[0]["content"])
            self.assertEqual(call["inputs"], json.loads(messages[1]["content"]))
            self.assertEqual(call["raw_response"], self.remote.calls[wire_index][3])
            self.assertEqual(call["output"], json.loads(call["raw_response"]))
        for _ in range(2):
            history = self.canvas.dispatch("GET", "/api/trials")["runs"]
            self.assertEqual([(r["run_id"], r["program_sha256"]) for r in history],
                             [(second_id, digest), (first_id, self.program)])
            self.assertEqual(draft(first_id), first)
            self.assertEqual(draft(second_id), second)
        self.assertEqual([call[0] for call in self.remote.calls], ["outline", "draft", "outline", "draft"])
        self.assertEqual(self.canvas.dispatch("GET", "/api/releases")["releases"], [])

        # Give the canvas a third, compilable prompt. Publish the second trial while both drafts await review.
        later = deepcopy(edited)
        later["prompts"][prompt_ref] = "当前草稿第三版。将正文按时间顺序组织。"
        latest_digest = self.canvas.dispatch("POST", "/api/compile", {"definition": later})["program_sha256"]
        self.assertNotIn(latest_digest, (self.program, digest))
        self.canvas.definition = later
        published = self.canvas.dispatch("POST", f"/api/trials/{second_id}/publish",
                                         {"program_sha256": digest, "confirmed": True})
        self.assertEqual(published["program_sha256"], digest)
        self.assertEqual(self.canvas.dispatch("GET", "/api/runs/" + second_id)["binding"], after["binding"])
        self.assertEqual(len(self.remote.messages), 4)

        # A reader's own material flows through the released prompt. The author's report stays in the trial.
        reader_inputs = {**INPUTS, "material": "本次收到七份问卷。"}
        preview = self.canvas.releases.start(published["app_id"], published["version"], reader_inputs,
                                             workspace_id=self.id(), actor_id="reader", request_key="public-draft")
        self.assertEqual(self.remote.messages[-1][0], second["messages"][0])
        self.assertEqual(json.loads(self.remote.messages[-1][1]["content"])["material"], reader_inputs["material"])
        self.assertIn(reader_inputs["material"], preview["candidate"]["payload"])
        self.assertNotIn(INPUTS["material"], preview["candidate"]["payload"])

    def failed_run(self, key):
        with self.canvas.executor.store.transaction() as conn:
            row = conn.execute("""
                SELECT run_id::text FROM orchpact_start_commands
                WHERE workspace_id=%s AND owner_id='editor' AND request_key=%s
            """, (self.id(), key)).fetchone()
        return "/api/runs/" + row["run_id"]

    def test_trace_survives_rollback_before_the_first_preview_without_double_dispatch(self):
        self.canvas.dispatch("POST", "/api/model", {"endpoint": self.remote.endpoint, "model": "loopback"})
        with patch.object(self.canvas.executor.store, "open_wait", side_effect=RuntimeError("checkpoint interrupted")):
            with self.assertRaisesRegex(RuntimeError, "checkpoint interrupted"):
                self.canvas.dispatch("POST", "/api/runs", self.command)
        base = self.failed_run("trial")
        before = [self.trace(base, "write@2", node) for node in ("outline", "compose")]
        self.assertEqual([len(calls) for calls in before], [1, 1])
        self.assertEqual([calls[0]["messages"] for calls in before], self.remote.messages)
        self.canvas = self.service()
        self.assertEqual(self.canvas.dispatch("POST", "/api/runs", self.command)["status"], "waiting")
        self.assertEqual(before, [self.trace(base, "write@2", node) for node in ("outline", "compose")])
        self.assertEqual(len(self.remote.messages), 2)

    def test_invalid_scalars_preserve_exact_reply_and_definitive_receipt(self):
        self.canvas.dispatch("POST", "/api/model", {"endpoint": self.remote.endpoint, "model": "loopback"})
        for index, reply in enumerate(("bad\0text", "bad\ud800text", json.dumps({"points": "bad\0text"}))):
            with self.subTest(index=index):
                self.remote.outline_text = reply
                key = "invalid-" + str(index)
                for _ in range(2):
                    with self.assertRaises(ExecutionError) as invalid:
                        self.canvas.dispatch("POST", "/api/runs", self.command | {"request_key": key})
                    self.assertEqual(invalid.exception.code, "model_response_invalid")
                base = self.failed_run(key)
                call, = self.trace(base, "write@2", "outline")
                self.assertEqual(call["status"], "invalid")
                self.assertEqual(call["raw_response"], reply)
                self.assertIsNone(call["output"])
                self.assertEqual(self.trace(base, "write@2", "outline"), [call])
                self.assertEqual(len(self.remote.messages), index + 1)
