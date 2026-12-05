"""Read-only, scoped keyset pagination of stored trials, including pre-timestamp snapshots."""

from copy import deepcopy
from datetime import datetime
import json
from pathlib import Path
import unittest
from unittest.mock import Mock
from uuid import uuid4

from psycopg.types.json import Jsonb

from orchpact.canvas import CanvasAPI, RequestError
from orchpact.compiler import compile_workflow
from orchpact.executor import ExecutionError
from legacy_host import LegacyExecutor as Executor
from orchpact.machine import initialize
from orchpact.store import PostgresStore
from pg_cluster import isolated_postgres


EXAMPLE = Path(__file__).resolve().parents[1] / "tests/fixtures/workflows/report-assistant/workflow.json"
INPUTS = {"topic": "试点报告", "material": "只在明确读取输入时展示的材料", "format": "text"}


class TrialHistoryStoreTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store = PostgresStore(cls.enterClassContext(isolated_postgres()))
        cls.store.install()
        cls.source = json.loads(EXAMPLE.read_bytes())
        cls.program = compile_workflow(cls.source)
        cls.state = initialize(cls.program, INPUTS)
        cls.legacy = sorted([str(uuid4()), str(uuid4())], reverse=True)
        # Restore the previous table shape in this disposable cluster before inserting historical rows.
        with cls.store.transaction() as conn:
            conn.execute("ALTER TABLE orchpact_runs DROP COLUMN started_at CASCADE")
            for run_id in cls.legacy:
                cls.store.create_run(conn, run_id, "migrated", "author", cls.program, {}, cls.state)
        cls.store.install()
        cls.store.install()

    def setUp(self):
        self.executor = Executor(self.store, {})
        self.canvas = CanvasAPI(deepcopy(self.source), self.executor, workspace_id=self.id(), actor_id="author")

    def seed(self, *, owner="author", workspace=None, program=None, release=False):
        run_id = str(uuid4())
        workspace = workspace or self.id()
        program = program or self.program
        with self.store.transaction() as conn:
            release_id = None
            pins = {}
            if release:
                pins = {"writer": {"interface": "core.text", "implementation_id": "history-fixture@1",
                                   "credits_per_call": 0}}
                version = self.store.publish(conn, workspace, program, bindings=pins)["version"]
                release_id = self.store.get_release(conn, workspace, program["application"]["id"], version)["release_id"]
            self.store.create_run(conn, run_id, workspace, owner, program, pins, self.state, release_id=release_id)
        return run_id

    def test_old_rows_remain_undated_and_keyset_works_through_ties_and_new_inserts(self):
        api = CanvasAPI(self.source, self.executor, workspace_id="migrated", actor_id="author")
        tied = sorted([str(uuid4()), str(uuid4())], reverse=True)
        with self.store.transaction() as conn:
            for run_id in tied:
                conn.execute("""
                    INSERT INTO orchpact_runs(run_id,workspace_id,owner_id,program,bindings,inputs,state,started_at)
                    VALUES (%s,'migrated','author',%s,'{}',%s,%s,'2025-01-01 00:00:00+00')
                """, (run_id, Jsonb(self.program), Jsonb(INPUTS), Jsonb(self.state)))
        first = api.dispatch("GET", "/api/trials?limit=1")
        self.assertEqual(first["next_cursor"], tied[0])
        run_id = self.seed(workspace="migrated")
        pages = list(first["runs"])
        cursor = first["next_cursor"]
        while cursor:
            self.assertLess(len(pages), 4)
            result = api.dispatch("GET", f"/api/trials?limit=1&cursor={cursor}")
            pages += result["runs"]
            cursor = result["next_cursor"]
        self.assertEqual([row["run_id"] for row in pages], tied + self.legacy)
        for row in pages:
            self.assertEqual(set(row), {"run_id", "status", "program_sha256", "started_at"})
            self.assertEqual(row["program_sha256"], self.program["program_sha256"])
            self.assertEqual(row["status"], "running")
        self.assertEqual([row["started_at"] for row in pages[-2:]], [None, None])
        latest = api.dispatch("GET", "/api/trials")["runs"][0]
        self.assertEqual(latest["run_id"], run_id)
        self.assertIsNotNone(datetime.fromisoformat(latest["started_at"]).tzinfo)
        self.assertEqual(api.dispatch("GET", f"/api/trials/{self.legacy[0]}/inputs")["inputs"], INPUTS)

    def test_foreign_trials_and_released_runs_are_invisible_to_all_history_reads(self):
        own = self.seed()
        other_source = deepcopy(self.source)
        other_source["application"]["id"] = "other-app"
        hidden = [self.seed(owner="another-author"), self.seed(workspace="another-workspace"),
                  self.seed(program=compile_workflow(other_source)), self.seed(release=True), str(uuid4())]
        self.assertEqual([row["run_id"] for row in self.canvas.dispatch("GET", "/api/trials")["runs"]], [own])
        for run_id in hidden:
            for path in (f"/api/trials/{run_id}/inputs", f"/api/trials/{run_id}/nodes", f"/api/trials?cursor={run_id}",
                         f"/api/runs/{run_id}/trace/write%402/compose"):
                with self.subTest(path=path), self.assertRaises(ExecutionError) as missing:
                    self.canvas.dispatch("GET", path)
                self.assertEqual(missing.exception.code, "not_found")
        for query in ("limit=0", "limit=101", "limit=-1", "limit=2&limit=3", "workspace_id=another-workspace"):
            with self.subTest(query=query), self.assertRaises(RequestError) as err:
                self.canvas.dispatch("GET", "/api/trials?" + query)
            self.assertEqual(err.exception.status, 400)

    def test_manifest_uses_frozen_nodes_including_unvisited_revision_after_a_draft_rename(self):
        run_id = self.seed()
        flow = self.canvas.definition["workflows"]["write@2"]
        flow["nodes"]["rewritten"] = flow["nodes"].pop("compose")
        flow["entry"] = "rewritten"
        self.executor._advance = Mock(side_effect=AssertionError("history must not advance execution"))
        self.executor._available = Mock(side_effect=AssertionError("history must not resolve model providers"))
        for _ in range(2):
            self.assertEqual(self.canvas.dispatch("GET", f"/api/trials/{run_id}/inputs"),
                             {"run_id": run_id, "inputs": INPUTS})
            manifest = self.canvas.dispatch("GET", f"/api/trials/{run_id}/nodes")
            self.assertEqual(manifest["run_id"], run_id)
            self.assertCountEqual(manifest["nodes"], [{"workflow": "write@2", "node": "compose"},
                                                       {"workflow": "revise@2", "node": "edit"}])
            self.assertEqual(self.canvas.dispatch("GET", f"/api/runs/{run_id}/trace/revise%402/edit")["calls"], [])
