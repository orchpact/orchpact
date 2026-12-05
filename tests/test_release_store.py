"""Publication numbering and immutable database links under concurrent authorship."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
from pathlib import Path
from runpy import run_path
from threading import Barrier
import unittest
from uuid import uuid4

import psycopg

from orchpact.compiler import compile_workflow
from orchpact.executor import ExecutionError
from legacy_host import LegacyExecutor as Executor
from orchpact.releases import Releases
from orchpact.store import PostgresStore
from pg_cluster import isolated_postgres


class ReleaseStorageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store = PostgresStore(cls.enterClassContext(isolated_postgres()))
        cls.store.install()
        source = Path(__file__).resolve().parents[1] / "tests/fixtures/workflows/report-assistant/workflow.json"
        cls.original = json.loads(source.read_bytes())
        cls.changed = deepcopy(cls.original)
        cls.changed["workflows"]["report@3"]["nodes"]["render"]["CALL"]["args"]["title"] = "$in.topic"

    def setUp(self):
        self.workspace = str(uuid4())
        self.releases = Releases(Executor(self.store, {}))

    def test_concurrent_publications_assign_one_version_per_digest(self):
        definitions = [self.original, self.changed] * 3
        barrier = Barrier(len(definitions))

        def publish(source):
            digest = compile_workflow(source)["program_sha256"]
            barrier.wait(timeout=10)
            return self.releases.publish(source, digest, workspace_id=self.workspace)

        with ThreadPoolExecutor(max_workers=len(definitions)) as pool:
            results = list(pool.map(publish, definitions))
        original, changed = results[:2]
        self.assertEqual(results, [original, changed] * 3)
        self.assertEqual({original["version"], changed["version"]}, {1, 2})
        history = self.releases.list("report-assistant", workspace_id=self.workspace)
        self.assertEqual(history, sorted((original, changed), key=lambda r: r["version"], reverse=True))
        for source, release in zip(definitions, results):
            snapshot = self.releases.get(release["app_id"], release["version"], workspace_id=self.workspace)
            self.assertEqual(snapshot["program"], compile_workflow(source))

    def test_database_freezes_releases_and_validates_run_origin(self):
        with self.store.transaction() as conn:
            original = compile_workflow(self.original)
            state = {"inputs": {"topic": "fixture", "material": "fixture", "format": "text"}}
            pins = {"writer": {"interface": "core.text", "implementation_id": "offline@1", "credits_per_call": 0}}
            published = self.store.publish(conn, self.workspace, original, bindings=pins)
            key = self.store.get_release(conn, self.workspace, published["app_id"], published["version"])["release_id"]
        for statement in ("UPDATE orchpact_releases SET version=2", "DELETE FROM orchpact_releases"):
            with self.subTest(statement=statement), self.assertRaises(psycopg.errors.RaiseException):
                with self.store.transaction() as conn:
                    conn.execute(statement + " WHERE release_id=%s", (key,))
        for workspace, program in ((str(uuid4()), original), (self.workspace, compile_workflow(self.changed))):
            with self.subTest(workspace=workspace), self.assertRaises(psycopg.errors.RaiseException):
                with self.store.transaction() as conn:
                    self.store.create_run(conn, uuid4(), workspace, "viewer", program, pins, state, release_id=key)
        for invalid in ({}, {"writer": {"interface": "core.text", "implementation_id": "offline@1"}},
                        {"writer": {**pins["writer"], "implementation_id": "stale@2"}}):
            with self.subTest(invalid=invalid), self.assertRaises(psycopg.errors.RaiseException):
                with self.store.transaction() as conn:
                    self.store.create_run(conn, uuid4(), self.workspace, "viewer", original, invalid, state,
                                          release_id=key)
        with self.store.transaction() as conn:
            run_id = uuid4()
            self.store.create_run(conn, run_id, self.workspace, "viewer", original, pins, state, release_id=key)
        with self.assertRaises(psycopg.errors.RaiseException), self.store.transaction() as conn:
            conn.execute("UPDATE orchpact_runs SET release_id=NULL WHERE run_id=%s", (run_id,))

    def test_legacy_unpinned_release_preserves_old_wait_and_receipt_but_rejects_new_effects(self):
        sample = Path(__file__).parent / "fixtures/workflows/report-assistant/offline_bindings.py"
        engine = Executor(self.store, run_path(str(sample))["offline_bindings"]())
        releases = Releases(engine)
        program = compile_workflow(self.original)
        result = releases.publish(self.original, program["program_sha256"], workspace_id=self.workspace)
        release = (result["app_id"], result["version"])
        identity = {"workspace_id": self.workspace, "actor_id": "owner"}
        inputs = {"topic": "测试", "material": "材料", "format": "text"}
        initial = releases.start(*release, inputs, request_key="original", **identity)
        with self.store.transaction() as conn:
            # Recreate one pre-snapshot release in this disposable database.
            conn.execute("ALTER TABLE orchpact_releases DROP CONSTRAINT orchpact_new_release_has_bindings")
            conn.execute("ALTER TABLE orchpact_releases DISABLE TRIGGER orchpact_frozen_release")
            conn.execute("UPDATE orchpact_releases SET binding_snapshot=NULL, snapshot_sha256=NULL WHERE workspace_id=%s",
                         (self.workspace,))
            conn.execute("ALTER TABLE orchpact_releases ENABLE TRIGGER orchpact_frozen_release")
        self.store.install()
        self.assertEqual(engine.available_resources(program, workspace_id=self.workspace, release=release), set())
        self.assertEqual(releases.start(*release, inputs, request_key="original", **identity), initial)
        self.assertEqual(releases.get_run(*release, initial["run_id"], **identity), initial)
        done = releases.submit(*release, initial["run_id"],
                               {"kind": "confirm", "fields": {}, "binding": initial["binding"]},
                               channel="explicit_confirmation", request_key="confirm", **identity)
        self.assertEqual(done["status"], "completed")
        with self.assertRaisesRegex(ExecutionError, "重新试运行并发布"):
            releases.start(*release, inputs, request_key="new", **identity)
        with self.assertRaises(psycopg.errors.RaiseException), self.store.transaction() as conn:
            old = self.store.get_run(conn, self.workspace, initial["run_id"])
            release_id = self.store.get_release(conn, self.workspace, *release)["release_id"]
            self.store.create_run(conn, uuid4(), self.workspace, "owner", program, old["bindings"], {"inputs": inputs},
                                  release_id=release_id)
