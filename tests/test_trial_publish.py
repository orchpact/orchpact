"""Promote only the selected trial's frozen program through the author API."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
from pathlib import Path
from threading import Barrier
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from orchpact.app_http import RequestError
from orchpact.bindings import OfflineBinding
from orchpact.canvas import CanvasAPI
from orchpact.compiler import compile_workflow
from orchpact.executor import ExecutionError
from legacy_host import LegacyExecutor as Executor
from orchpact.machine import initialize
from orchpact.store import PostgresStore
from pg_cluster import isolated_postgres


EXAMPLE = Path(__file__).resolve().parents[1] / "tests/fixtures/workflows/report-assistant/workflow.json"
INPUTS = {"topic": "离线调查", "material": "仅供本次预览的材料。", "format": "text"}


class TrialPublicationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store = PostgresStore(cls.enterClassContext(isolated_postgres()))
        cls.store.install()

    def setUp(self):
        self.writer = Mock(side_effect=lambda *, prompt, args: {"title": args["topic"], "body": prompt + args["material"]})
        self.executor = Executor(self.store, {"writer": OfflineBinding("core.text", "local.writer@1", self.writer)})
        self.source = json.loads(EXAMPLE.read_bytes())
        self.api = CanvasAPI(self.source, self.executor, workspace_id=self.id(), actor_id="author")
        self.program = compile_workflow(self.source)
        self.confirm = {"program_sha256": self.program["program_sha256"], "confirmed": True}

    def publish(self, run_id, payload):
        return self.api.dispatch("POST", f"/api/trials/{run_id}/publish", payload)

    def test_concurrent_confirmations_publish_the_chosen_program_and_leave_review_open(self):
        first = self.executor.start(self.program, INPUTS, **self.api.identity)
        run_path = "/api/runs/" + first["run_id"]
        original_view = self.api.dispatch("GET", run_path)
        self.source["prompts"]["write"] += "把每节写成问答。"
        second = self.executor.start(compile_workflow(self.source), INPUTS, **self.api.identity)
        self.source["prompts"]["write"] = "画布上尚未试运行的第三种写法。"
        self.assertNotEqual(first["candidate"]["payload"], second["candidate"]["payload"])

        barrier = Barrier(2)

        def confirm():
            barrier.wait(timeout=10)
            return self.publish(first["run_id"], self.confirm)

        with (
            patch("orchpact.releases.compile_workflow", side_effect=AssertionError("unexpected compilation")),
            patch.object(self.executor, "_available", side_effect=AssertionError("unexpected resource resolution")),
            ThreadPoolExecutor(2) as pool,
        ):
            one, two = [pool.submit(confirm) for _ in range(2)]
            release = one.result(timeout=10)
            self.assertEqual(two.result(timeout=10), release)
        self.assertEqual(release, {"app_id": "report-assistant", "version": 1,
                                   "program_sha256": self.program["program_sha256"], "url": "/apps/report-assistant/v/1"})
        self.assertEqual(self.api.releases.get("report-assistant", 1, workspace_id=self.id())["program"], self.program)
        self.assertEqual(self.api.dispatch("GET", run_path), original_view)

        completed = self.api.dispatch("POST", run_path + "/confirm", {
            "kind": "confirm", "binding": first["binding"], "fields": {}, "request_key": "accept-first",
        })
        self.assertEqual(completed["status"], "completed")
        self.assertEqual(self.publish(first["run_id"], self.confirm), release)
        self.assertEqual(self.api.dispatch("GET", "/api/releases"), {"releases": [release]})
        self.assertEqual(self.writer.call_count, 2)

    def test_requires_explicit_confirmation_exact_run_digest_and_an_observed_checkpoint(self):
        waiting = self.executor.start(self.program, INPUTS, **self.api.identity)["run_id"]
        for payload in (None, {"program_sha256": self.confirm["program_sha256"]}, {"confirmed": True},
                        {**self.confirm, "confirmed": False}, {**self.confirm, "confirmed": 1},
                        {**self.confirm, "program_sha256": None}, {**self.confirm, "definition": self.source}):
            with self.subTest(payload=payload), self.assertRaises(RequestError) as err:
                self.publish(waiting, payload)
            self.assertEqual(err.exception.status, 400)
        with self.assertRaises(ExecutionError) as err:
            self.publish(waiting, {**self.confirm, "program_sha256": "0" * 64})
        self.assertEqual(err.exception.code, "stale_compilation")

        initial = str(uuid4())
        with self.store.transaction() as conn:
            self.store.create_run(conn, initial, self.id(), "author", self.program, {}, initialize(self.program, INPUTS))
        with self.assertRaises(ExecutionError) as err:
            self.publish(initial, self.confirm)
        self.assertEqual(err.exception.code, "trial_not_ready")
        self.assertEqual(self.api.dispatch("GET", "/api/releases"), {"releases": []})

    def test_published_runs_and_foreign_trials_are_inaccessible(self):
        self.api.releases.publish(self.source, self.program["program_sha256"], workspace_id=self.id())
        released = self.api.releases.start("report-assistant", 1, INPUTS, **self.api.identity)
        other_app = deepcopy(self.source)
        other_app["application"]["id"] = "other-app"
        attempts = [
            self.executor.start(self.program, INPUTS, workspace_id="other-workspace", actor_id="author"),
            self.executor.start(self.program, INPUTS, workspace_id=self.id(), actor_id="other-actor"),
            self.executor.start(compile_workflow(other_app), INPUTS, **self.api.identity),
            released, {"run_id": str(uuid4())},
        ]
        before = self.api.dispatch("GET", "/api/releases")
        for trial in attempts:
            with self.subTest(run_id=trial["run_id"]), self.assertRaises(ExecutionError) as err:
                self.publish(trial["run_id"], self.confirm)
            self.assertEqual(err.exception.code, "not_found")
        self.assertEqual(self.api.dispatch("GET", "/api/releases"), before)
