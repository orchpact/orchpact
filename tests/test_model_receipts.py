"""Real PostgreSQL boundaries with a deterministic substitute for the provider transport."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from copy import deepcopy
from io import StringIO
import json
import os
from pathlib import Path
from threading import Event
import unittest
from unittest.mock import patch

from orchpact.__main__ import main
from orchpact.compiler import compile_workflow
from orchpact.executor import ExecutionError
from legacy_host import LegacyExecutor as Executor
from orchpact.model_calls import authoring_binding, reconcile_model_failure, reconcile_model_result
from orchpact.store import PostgresStore
from orchpact.workspace_models import ModelError, ModelRequestRejected, ModelResponseInvalid, WorkspaceModels, WorkspaceTextModel
from pg_cluster import isolated_postgres


SOURCE = Path(__file__).resolve().parents[1] / "tests/fixtures/workflows/report-assistant/workflow.json"
INPUTS = {"topic": "研发", "material": "回归完成", "format": "text"}


class ModelReceiptTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dsn = cls.enterClassContext(isolated_postgres(legacy_metering=True))
        cls.store = PostgresStore(cls.dsn)
        cls.store.install()

    def setUp(self):
        self.ws = self.id()
        self.identity = {"workspace_id": self.ws, "actor_id": "reader"}
        self.models = WorkspaceModels(self.store)
        self.first = self.models.configure(self.ws, endpoint="http://127.0.0.1:9999/completions", model="first")
        self.source = json.loads(SOURCE.read_bytes())
        self.program = compile_workflow(self.source)
        self.engine = Executor(self.store, {}, models=self.models)
        self.calls = []

        def respond(model, *, prompt, args, output_type, types, request_key):
            self.calls.append((model.model, deepcopy(args), request_key))
            self.assertEqual(output_type, "Draft")
            self.assertEqual(types[output_type]["record"]["title"], "NonemptyText")
            if "note" in args:
                return {"title": args["title"], "body": args["body"] + args["note"]}
            return {"title": args["topic"], "body": args["material"]}

        self.enterContext(patch.object(WorkspaceTextModel, "invoke_record", respond))

    def start(self, key="initial"):
        return self.engine.start(self.program, INPUTS, **self.identity, request_key=key)

    def action(self, preview, kind="revise", key="change", note="补充"):
        return self.engine.submit(preview["run_id"],
            {"binding": preview["binding"], "kind": kind, "fields": {"note": note} if kind == "revise" else {}},
            channel="form" if kind == "revise" else "explicit_confirmation", request_key=key, **self.identity)

    def receipts(self):
        with self.store.transaction() as conn:
            return conn.execute("SELECT call_id::text, reserved_credits, completed, implementation_id, result "
                                "FROM orchpact_model_calls WHERE workspace_id=%s", (self.ws,)).fetchall()

    def test_reserve_committed_before_dispatch_and_no_repeat_after_unknown_result(self):
        def unknown(model, **data):
            receipt, = self.receipts()
            self.assertFalse(receipt["completed"])
            self.assertEqual(receipt["call_id"], data["request_key"])
            raise ModelError("响应丢失")

        with self.assertRaises(ExecutionError) as missing:
            self.start(None)
        self.assertEqual(missing.exception.code, "request_key_required")
        with patch.object(WorkspaceTextModel, "invoke_record", autospec=True, side_effect=unknown) as provider:
            for step in range(2):
                with self.assertRaises(ExecutionError) as rejected:
                    self.start()
                self.assertEqual(rejected.exception.code, "model_outcome_unknown")
                self.engine = Executor(PostgresStore(self.dsn), {})
            provider.assert_called_once()
        self.assertEqual(len(self.receipts()), 1)

    def test_completed_call_recovered_after_command_rollback_without_rebilling(self):
        # Two separate model CALLs in one child, to prove that the ordinal alone never aliases their results.
        nodes = self.source["workflows"]["write@2"]["nodes"]
        nodes["compose_more"] = deepcopy(nodes["compose"])
        nodes["compose"]["next"] = {"to": "compose_more", "args": {"draft": "$out"}}
        nodes["compose_more"]["params"] = {"draft": "Ref<Draft>"}
        nodes["compose_more"]["CALL"]["args"]["material"] = "$draft.body"
        self.program = compile_workflow(self.source)
        with patch.object(self.store, "open_wait", side_effect=RuntimeError("crash before checkpoint")):
            with self.assertRaises(RuntimeError):
                self.start()
        self.assertEqual(len(self.calls), 2)
        self.assertNotEqual(self.calls[0][2], self.calls[1][2])
        self.assertTrue(all(row["completed"] for row in self.receipts()))
        replacement = self.models.configure(self.ws, endpoint="http://127.0.0.1:9999/completions", model="replacement")
        self.engine = Executor(PostgresStore(self.dsn), {})
        initial = self.start()
        self.assertEqual(len(self.calls), 2)
        changed = self.action(initial)
        self.assertEqual(len(self.calls), 3)
        self.assertEqual(self.calls[-1][0], "first")
        self.assertEqual(changed["candidate"]["source"]["derived_from"], initial["binding"]["source_revision"])
        self.assertEqual(self.action(initial), changed)
        self.assertEqual(self.start(), initial)
        final = self.action(changed, "confirm", "accept")
        self.assertEqual(final["candidate"], changed["candidate"])
        self.assertEqual(len(self.calls), 3)
        self.assertTrue(all(row["implementation_id"] == self.first["implementation_id"] for row in self.receipts()))
        self.start("next-start")
        self.assertEqual(self.calls[-1][0], "replacement")
        self.assertNotEqual(replacement["implementation_id"], self.first["implementation_id"])

    def test_unknown_revision_blocks_another_action_at_the_same_wait(self):
        initial = self.start()
        with patch.object(WorkspaceTextModel, "invoke_record", side_effect=ModelError("unknown")) as remote:
            for key in ("first-attempt", "different-key"):
                with self.assertRaises(ExecutionError) as rejected:
                    self.action(initial, key=key)
                self.assertEqual(rejected.exception.code, "model_outcome_unknown")
            for kind in ("revise", "confirm"):
                with self.assertRaises(ExecutionError) as conflict:
                    self.action(initial, kind, "another", "不同意见")
                self.assertEqual(conflict.exception.code, "idempotency_conflict")
            remote.assert_called_once()
        self.assertEqual(self.engine.get(initial["run_id"], **self.identity), initial)

    def test_budget_shared_between_initial_run_and_revision(self):
        self.source["budget"]["max_credits"] = 1
        self.program = compile_workflow(self.source)
        preview = self.start()
        with self.assertRaises(ExecutionError) as over:
            self.action(preview)
        self.assertEqual(over.exception.code, "budget_exceeded")
        self.assertEqual([r["reserved_credits"] for r in self.receipts()], [1])
        self.assertEqual(self.action(preview, "confirm", "accept")["status"], "completed")

    def test_wrong_record_fields_are_rejected_and_original_result_is_reused(self):
        with patch.object(WorkspaceTextModel, "invoke_record", return_value={"mistake": "no draft"}) as provider:
            for _ in range(2):
                with self.assertRaisesRegex(ExecutionError, r"write@2 / compose.*Draft.*缺少字段 body, title.*多出 1 个"):
                    self.start()
            provider.assert_called_once()
        self.assertTrue(self.receipts()[0]["completed"])

    def test_existing_field_failure_is_located_without_replaying_the_provider(self):
        old_diagnostic = "Draft: expected precisely fields ['body', 'title']"
        with patch.object(WorkspaceTextModel, "invoke_record", side_effect=ModelResponseInvalid(old_diagnostic)) as provider:
            for _ in range(2):
                with self.assertRaises(ExecutionError) as failed:
                    self.start()
                self.assertEqual(failed.exception.code, "model_response_invalid")
                self.assertIn("write@2 / compose", str(failed.exception))
                self.assertIn("body, title", str(failed.exception))
                self.assertNotIn("expected precisely fields", str(failed.exception))
            provider.assert_called_once()
        self.assertEqual(self.receipts()[0]["result"], old_diagnostic)

    def test_failed_revision_keeps_the_reviewed_draft_confirmable(self):
        for failure in (ModelRequestRejected("拒绝访问"), ModelResponseInvalid("返回的记录无效")):
            with self.subTest(code=failure.code):
                first = self.start(failure.code)
                with patch.object(WorkspaceTextModel, "invoke_record", side_effect=failure) as remote:
                    for _ in range(2):
                        with self.assertRaises(ExecutionError) as refused:
                            self.action(first)
                        self.assertEqual(refused.exception.code, failure.code)
                    final = self.action(first, "confirm", "accept")
                    self.assertEqual(final["candidate"], first["candidate"])
                    remote.assert_called_once()

    def test_explicitly_rejected_revision_releases_its_budget_reservation(self):
        self.source["budget"]["max_credits"] = 2
        self.program = compile_workflow(self.source)
        preview = self.start()
        with patch.object(WorkspaceTextModel, "invoke_record", side_effect=ModelRequestRejected("refused")):
            with self.assertRaisesRegex(ExecutionError, "refused"):
                self.action(preview)
        revised = self.action(preview, key="corrected", note="补充审阅证据")
        self.assertIn("补充审阅证据", revised["candidate"]["payload"])

    def test_author_call_recovery_is_scoped_and_never_consumes_run_budget(self):
        params = {"prompt": "Translate", "args": {"description": "outline"}}
        key = "generation"
        def wrapped(owner):
            return authoring_binding(self.store, self.models.author(self.ws), workspace_id=self.ws,
                                     actor_id=owner, request_key=key)
        with patch.object(WorkspaceTextModel, "invoke", return_value='{"proposal":1}') as remote:
            self.assertEqual(wrapped("editor").invoke(**params), '{"proposal":1}')
            self.models.configure(self.ws, endpoint="http://127.0.0.1:9999/completions", model="other")
            self.assertEqual(wrapped("editor").invoke(**params), '{"proposal":1}')
            remote.assert_called_once()
            self.assertEqual(wrapped("second-editor").invoke(**params), '{"proposal":1}')
            with self.assertRaises(ExecutionError) as conflict:
                wrapped("editor").invoke(prompt="Translate", args={"description": "changed"})
            self.assertEqual(conflict.exception.code, "idempotency_conflict")
            self.assertEqual(remote.call_count, 2)
        self.assertTrue(all(r["reserved_credits"] is None for r in self.receipts()))

    def test_same_start_key_from_two_sessions_issues_a_single_model_call(self):
        pending, release = Event(), Event()
        def synchronize(*args, **kwargs):
            pending.set()
            self.assertTrue(release.wait(5))
            return {"title": "一次出稿", "body": "同一份稿件"}
        with patch.object(WorkspaceTextModel, "invoke_record", autospec=True, side_effect=synchronize) as remote:
            with ThreadPoolExecutor(max_workers=2) as workers:
                first = workers.submit(self.start)
                self.assertTrue(pending.wait(5))
                second = workers.submit(self.start)
                release.set()
                a, b = first.result(10), second.result(10)
        self.assertEqual(a, b)
        remote.assert_called_once()
        with self.assertRaises(ExecutionError) as changed:
            self.engine.start(self.program, INPUTS | {"topic": "其他主题"}, request_key="initial", **self.identity)
        self.assertEqual(changed.exception.code, "idempotency_conflict")

    def test_verified_provider_response_resumes_original_unknown_call(self):
        with patch.object(WorkspaceTextModel, "invoke_record", side_effect=ModelError("lost")) as remote:
            with self.assertRaises(ExecutionError):
                self.start()
        row, = self.receipts()
        known = {"title": "供应商原结果", "body": "已核实"}
        evidence = {"call_id": row["call_id"], "implementation_id": row["implementation_id"],
                    "provider_receipt": "provider-receipt-9", "result": known}
        with self.assertRaises(ExecutionError) as hidden:
            reconcile_model_result(self.store, workspace_id="another-workspace", **evidence)
        self.assertEqual(hidden.exception.code, "not_found")
        with self.assertRaisesRegex(ExecutionError, "缺少字段 body"):
            reconcile_model_result(self.store, workspace_id=self.ws, **(evidence | {"result": {"title": "缺少正文"}}))
        self.assertFalse(self.receipts()[0]["completed"])
        for _ in range(2):
            reconcile_model_result(self.store, workspace_id=self.ws, **evidence)
        with self.assertRaises(ExecutionError):
            reconcile_model_result(self.store, workspace_id=self.ws, **(evidence | {"result": {"other": "result"}}))
        self.engine = Executor(PostgresStore(self.dsn), {})
        recovered = self.start()
        self.assertEqual(recovered["candidate"]["source"]["value"], known)
        remote.assert_called_once()
        self.assertEqual(self.calls, [])

    def test_reconciliation_does_not_race_a_live_dispatch(self):
        started, finish = Event(), Event()

        def respond(*args, **kwargs):
            started.set()
            self.assertTrue(finish.wait(5))
            return {"title": "原调用", "body": "等待响应"}

        with patch.object(WorkspaceTextModel, "invoke_record", side_effect=respond) as remote:
            with ThreadPoolExecutor(max_workers=1) as worker:
                first = worker.submit(self.start)
                try:
                    self.assertTrue(started.wait(5))
                    row, = self.receipts()
                    with self.assertRaises(ExecutionError) as conflict:
                        reconcile_model_failure(self.store, workspace_id=self.ws, call_id=row["call_id"],
                                                implementation_id=row["implementation_id"], outcome="not-executed",
                                                provider_receipt="investigation-open")
                    self.assertEqual(conflict.exception.code, "model_call_in_flight")
                    self.assertFalse(self.receipts()[0]["completed"])
                finally:
                    finish.set()
                self.assertEqual(first.result(10)["candidate"]["source"]["value"]["title"], "原调用")
            remote.assert_called_once()

    def test_verified_failure_unlocks_wait_without_resending_the_previous_request(self):
        self.source["budget"]["max_credits"] = 2
        self.program = compile_workflow(self.source)
        for outcome in ("not-executed", "rejected", "invalid-response"):
            with self.subTest(outcome=outcome):
                preview = self.start(outcome)
                with patch.object(WorkspaceTextModel, "invoke_record", side_effect=ModelError("unknown")) as remote:
                    with self.assertRaises(ExecutionError) as unknown:
                        self.action(preview)
                    pending, = [row for row in self.receipts() if not row["completed"]]
                    self.assertEqual(unknown.exception.code, "model_outcome_unknown")
                    self.assertIn(pending["call_id"], str(unknown.exception))
                    evidence = {"workspace_id": self.ws, "call_id": pending["call_id"],
                                "implementation_id": pending["implementation_id"], "provider_receipt": "verified-outcome"}
                    for _ in range(2):
                        reconcile_model_failure(self.store, **evidence, outcome=outcome)
                    with self.assertRaises(ExecutionError) as conflict:
                        reconcile_model_failure(
                            self.store, **(evidence | {"provider_receipt": "different"}), outcome=outcome)
                    self.assertEqual(conflict.exception.code, "idempotency_conflict")
                    with self.assertRaises(ExecutionError) as replay:
                        self.action(preview)
                    expected = "model_response_invalid" if outcome == "invalid-response" else "model_request_rejected"
                    self.assertEqual(replay.exception.code, expected)
                    remote.assert_called_once()
                if outcome == "invalid-response":
                    with self.assertRaises(ExecutionError) as over:
                        self.action(preview, key="changed", note="另一份修改")
                    self.assertEqual(over.exception.code, "budget_exceeded")
                    final = self.action(preview, "confirm", "accept")
                    self.assertEqual(final["candidate"], preview["candidate"])
                else:
                    changed = self.action(preview, key="changed", note="另一份修改")
                    self.assertIn("另一份修改", changed["candidate"]["payload"])

    def test_trusted_cli_lists_and_settles_call_by_workspace(self):
        with patch.object(WorkspaceTextModel, "invoke_record", side_effect=ModelError("lost")) as remote:
            with self.assertRaises(ExecutionError):
                self.start()
        row, = self.receipts()
        commands = [
            ["pending", "--call", row["call_id"]],
            ["reconcile", "--call", row["call_id"], "--implementation", row["implementation_id"],
             "--receipt", "verified-ticket", "--outcome", "rejected"],
            ["pending", "--call", row["call_id"]],
        ]
        results = []
        with patch.dict(os.environ, {"ORCHPACT_DATABASE_URL": self.dsn}):
            for cmd in commands:
                with redirect_stdout(StringIO()) as output:
                    self.assertEqual(main(["model-calls", *cmd, "--workspace", self.ws]), 0)
                    results.append(json.loads(output.getvalue()))
        self.assertEqual(results[0][0]["call_id"], row["call_id"])
        self.assertEqual(results[1]["outcome"], "rejected")
        self.assertEqual(results[2], [])
        with self.assertRaises(ExecutionError) as replay:
            self.start()
        self.assertEqual(replay.exception.code, "model_request_rejected")
        remote.assert_called_once()
