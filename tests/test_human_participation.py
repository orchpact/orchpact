"""PostgreSQL authority, disclosure, and payment boundaries for compiled human waits."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
import unittest
from unittest.mock import patch

from orchpact.bindings import OfflineBinding
from orchpact.compiler import compile_workflow
from orchpact.executor import ExecutionError
from legacy_host import LegacyExecutor as Executor
from orchpact.flowfile_reader import parse
from orchpact.model_calls import reconcile_model_failure
from orchpact.store import PostgresStore
from orchpact.workspace_models import ModelError, WorkspaceModels, WorkspaceTextModel
from pg_cluster import isolated_postgres
from test_human_instruction import WORKFLOW


class HumanParticipationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store = PostgresStore(cls.enterClassContext(isolated_postgres(legacy_metering=True)))
        cls.store.install()

    def setUp(self):
        self.ws = self.id()
        source = parse(WORKFLOW)
        # Returning regenerates a private owner prompt, useful for testing what a reviewer may read.
        source["workflows"]["main@1"]["nodes"]["decide"]["cases"]["send_back"] = {"to": "write", "args": {}}
        self.program = compile_workflow(source)
        self.engine = Executor(self.store, {"writer": OfflineBinding("core.text", "fixture@1", lambda *, args, prompt: args)})
        self.publish()
        self.run = None
        self.store.grant_role(self.ws, "owner", "operations")
        self.store.grant_role(self.ws, "reviewer", "operations")

    def publish(self):
        with self.store.transaction() as conn:
            pins = self.engine.publication_bindings(conn, self.ws, self.program)
            row = self.store.publish(conn, self.ws, self.program, bindings=pins)
        self.release = row["app_id"], row["version"]

    def open_review(self):
        first = self.engine.start_published(*self.release, {"text": "private owner instructions"},
                                            workspace_id=self.ws, actor_id="owner", request_key="start")
        self.run = first["run_id"]
        self.assertEqual(self.inbox("reviewer"), [])
        status = self.submit(first, "owner", "send", "send", material="public evidence")
        self.assertFalse(status["can_act"])
        self.assertNotIn("binding", status)
        self.assertEqual(self.view("owner"), status)
        current = self.view("reviewer")
        self.assertEqual(current["candidate"]["payload"], "public evidence")
        self.assertEqual(set(current["candidate"]["source"]), {"revision_id"})
        return current

    def submit(self, wait, actor, action, key, *, retry_failed=None, **fields):
        return self.engine.submit(self.run, {"binding": wait["binding"], "kind": action, "fields": fields},
                                  workspace_id=self.ws, actor_id=actor, release=self.release, request_key=key,
                                  channel="explicit_confirmation" if action == "approve" else "form",
                                  retry_failed=retry_failed)

    def inbox(self, actor, **scope):
        return self.engine.inbox(**({"workspace_id": self.ws, "actor_id": actor, "release": self.release} | scope))

    def view(self, actor, **scope):
        return self.engine.get(self.run, **({"workspace_id": self.ws, "actor_id": actor, "release": self.release} | scope))

    def test_inbox_revocation_and_replayed_receipt_hide_private_owner_wait(self):
        current = self.open_review()
        self.assertEqual(self.inbox("reviewer"), [{"run_id": self.run, "role": "operations",
                                                  "label": "审核材料", "binding": current["binding"]}])
        self.assertEqual(self.inbox("owner"), [])
        self.store.grant_role("another workspace", "other", "operations")
        for actor, scope in [("other", {}), ("reviewer", {"workspace_id": "another workspace"}),
                             ("reviewer", {"release": ("intervention", 2)}), ("reviewer", {"release": None})]:
            with self.subTest(actor=actor, scope=scope), self.assertRaises(ExecutionError):
                self.view(actor, **scope)
        with self.assertRaises(ExecutionError) as denied:
            self.submit(current, "owner", "approve", "self")
        self.assertEqual(denied.exception.code, "wrong_actor")
        self.assertTrue(self.store.revoke_role(self.ws, "reviewer", "operations"))
        self.assertEqual(self.inbox("reviewer"), [])
        with self.assertRaises(ExecutionError):
            self.submit(current, "reviewer", "approve", "stale-membership")
        self.store.grant_role(self.ws, "reviewer", "operations")
        with patch.object(self.engine, "_advance", side_effect=ExecutionError("private owner instructions")):
            with self.assertRaises(ExecutionError) as failed:
                self.submit(current, "reviewer", "send_back", "retry", note="more evidence")
        self.assertNotIn("private owner instructions", str(failed.exception))
        receipt = self.submit(current, "reviewer", "send_back", "return", note="more evidence")
        self.assertEqual(set(receipt), {"run_id", "event_id", "status", "action"})
        self.assertEqual(self.inbox("reviewer"), [])
        with self.assertRaises(ExecutionError):
            self.view("reviewer")
        self.assertEqual(self.view("owner")["candidate"]["payload"], "private owner instructions")
        self.assertEqual(receipt, self.submit(current, "reviewer", "send_back", "return", note="more evidence"))
        self.store.revoke_role(self.ws, "reviewer", "operations")
        with self.assertRaises(ExecutionError):
            self.submit(current, "reviewer", "send_back", "return", note="more evidence")

    def test_two_reviewers_cannot_both_accept_or_read_the_final_result(self):
        current = self.open_review()
        self.store.grant_role(self.ws, "colleague", "operations")
        start = Barrier(2)

        def decide(actor):
            start.wait(timeout=5)
            try:
                return actor, self.submit(current, actor, "approve", "ok")
            except ExecutionError as error:
                return actor, error.code

        with ThreadPoolExecutor(max_workers=2) as workers:
            decisions = list(workers.map(decide, ["reviewer", "colleague"]))
        winners = [(actor, result) for actor, result in decisions if isinstance(result, dict)]
        self.assertEqual(len(winners), 1)
        actor, receipt = winners[0]
        self.assertEqual(self.submit(current, actor, "approve", "ok"), receipt)
        result = self.view("owner")
        self.assertEqual(result["acceptance"]["actor_id"], actor)
        self.assertEqual(result["acceptance"]["event_id"], receipt["event_id"])
        self.assertEqual(result["binding"], current["binding"])
        for reviewer in ("reviewer", "colleague"):
            self.assertEqual(self.inbox(reviewer), [])
            with self.assertRaises(ExecutionError):
                self.view(reviewer)
        with self.store.transaction() as conn:
            evidence = conn.execute("""
                SELECT a.actor_id, w.consumed_by, p.actor_id AS receipt_actor
                FROM orchpact_acceptances a JOIN orchpact_waits w USING (run_id, wait_id, event_id)
                JOIN orchpact_receipts p USING (run_id, event_id) WHERE a.run_id=%s
            """, (self.run,)).fetchall()
        self.assertEqual(evidence, [{"actor_id": actor, "consumed_by": actor, "receipt_actor": actor}])

    def test_reviewer_continuation_uses_original_payer_and_recovers_after_checkpoint_rollback(self):
        models = WorkspaceModels(self.store)
        models.configure(self.ws, endpoint="http://127.0.0.1:9999/completions", model="offline-transport")
        self.engine = Executor(self.store, {}, models=models)
        self.publish()
        with patch.object(WorkspaceTextModel, "invoke_record", autospec=True,
                          side_effect=lambda model, **kw: kw["args"]) as provider:
            current = self.open_review()
            with patch.object(self.store, "open_wait", side_effect=RuntimeError("crash")), self.assertRaises(RuntimeError):
                self.submit(current, "reviewer", "send_back", "return", note="redo")
            self.assertEqual(provider.call_count, 3)
            self.store.grant_role(self.ws, "colleague", "operations")
            with self.assertRaises(ExecutionError) as error:
                self.submit(current, "colleague", "send_back", "mine", note="redo")
            self.assertEqual(error.exception.code, "idempotency_conflict")
            self.engine = Executor(self.store, {})
            receipt = self.submit(current, "reviewer", "send_back", "return", note="redo")
            self.assertEqual(self.submit(current, "reviewer", "send_back", "return", note="redo"), receipt)
            self.assertEqual(provider.call_count, 3)
        with self.store.transaction() as conn:
            rows = conn.execute("SELECT owner_id, sum(reserved_credits) AS credits FROM orchpact_model_calls "
                                "WHERE run_id=%s GROUP BY owner_id", (self.run,)).fetchall()
        self.assertEqual(rows, [{"owner_id": "owner", "credits": 3}])

    def test_same_approval_retries_only_after_known_failure_and_reuses_prior_results(self):
        source = parse(WORKFLOW.replace("actions = [approve, send_back]", "actions = [approve]")
                       .replace("approve -> accept(event = $event) send_back -> ask(draft = $event.subject.source)",
                                "approve -> accept(event = $event)")
                       .replace('prompt compose = "保存材料"', 'prompt compose = "保存材料"\nprompt prepare = "预处理"')
                       .replace('-> finish(done = $accepted)', '''-> prepare(done = $accepted) }
  node prepare(done = Accepted<Candidate>) { CALL writer(body = $done.candidate.payload) prompt prepare
    result { store = revision type = Draft } -> verify(done = $done, draft = $out) }
  node verify(done = Accepted<Candidate>, draft = Ref<Draft>) { CALL writer(body = $draft.body) prompt compose
    result { store = revision type = Draft } -> finish(done = $done)'''))
        self.program = compile_workflow(source)
        models = WorkspaceModels(self.store)
        model = models.configure(self.ws, endpoint="http://127.0.0.1:9999/completions", model="offline")
        self.engine = Executor(self.store, {}, models=models)
        self.publish()
        verify_attempts = []

        def respond(model, *, prompt, args, request_key, **kwargs):
            if prompt == "预处理":
                return {"body": "private intermediate"}
            if args["body"] == "private intermediate":
                verify_attempts.append(request_key)
                if len(verify_attempts) == 1:
                    raise ModelError("provider result unknown")
                if len(verify_attempts) == 2:
                    return {"invalid": "private intermediate"}
            return args

        with patch.object(WorkspaceTextModel, "invoke_record", autospec=True, side_effect=respond) as provider:
            current = self.open_review()
            with self.assertRaises(ExecutionError) as unknown:
                self.submit(current, "reviewer", "approve", "approve")
            self.assertEqual(unknown.exception.code, "model_outcome_unknown")
            first, = verify_attempts
            with self.assertRaises(ExecutionError) as blocked:
                self.submit(current, "reviewer", "approve", "new", retry_failed=first)
            self.assertEqual(blocked.exception.code, "retry_not_available")
            reconcile_model_failure(self.store, workspace_id=self.ws, call_id=first,
                                    implementation_id=model["implementation_id"], outcome="not-executed",
                                    provider_receipt="confirmed-never-sent")
            with self.assertRaises(ExecutionError) as original:
                self.submit(current, "reviewer", "approve", "approve")
            self.assertEqual(original.exception.failed_call_id, first)
            self.assertEqual(original.exception.code, "model_request_rejected")
            self.store.grant_role(self.ws, "colleague", "operations")
            with self.assertRaises(ExecutionError) as other:
                self.submit(current, "colleague", "approve", "new", retry_failed=first)
            self.assertEqual(other.exception.code, "retry_not_available")
            with self.assertRaises(ExecutionError) as reused:
                self.submit(current, "reviewer", "approve", "approve", retry_failed=first)
            self.assertEqual(reused.exception.code, "idempotency_conflict")
            for _ in range(2):
                with self.assertRaises(ExecutionError) as invalid:
                    self.submit(current, "reviewer", "approve", "new", retry_failed=first)
                self.assertEqual(invalid.exception.code, "model_response_invalid")
                self.assertEqual(invalid.exception.failed_call_id, verify_attempts[-1])
                self.assertNotIn("private intermediate", str(invalid.exception))
            second = verify_attempts[-1]
            receipt = self.submit(current, "reviewer", "approve", "third", retry_failed=second)
            self.assertEqual(receipt, self.submit(current, "reviewer", "approve", "third", retry_failed=second))
            self.assertEqual(len(verify_attempts), 3)
            self.assertEqual(provider.call_count, 6)  # Two setup calls, one prepare, three verify attempts.
        self.assertEqual(self.view("owner")["acceptance"]["actor_id"], "reviewer")
        self.assertEqual(self.view("owner")["binding"], current["binding"])
