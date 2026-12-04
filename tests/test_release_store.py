"""Publication numbering and immutable database links under concurrent authorship."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
from pathlib import Path
from threading import Barrier
import unittest
from uuid import uuid4

import psycopg

from orchpact.compiler import compile_workflow
from orchpact.executor import Executor
from orchpact.releases import Releases
from orchpact.store import PostgresStore
from pg_cluster import isolated_postgres


class ReleaseStorageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store = PostgresStore(cls.enterClassContext(isolated_postgres()))
        cls.store.install()
        source = Path(__file__).resolve().parents[1] / "examples/report-assistant/workflow.json"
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
            published = self.store.publish(conn, self.workspace, original)
            key = self.store.get_release(conn, self.workspace, published["app_id"], published["version"])["release_id"]
        for statement in ("UPDATE orchpact_releases SET version=2", "DELETE FROM orchpact_releases"):
            with self.subTest(statement=statement), self.assertRaises(psycopg.errors.RaiseException):
                with self.store.transaction() as conn:
                    conn.execute(statement + " WHERE release_id=%s", (key,))
        for workspace, program in ((str(uuid4()), original), (self.workspace, compile_workflow(self.changed))):
            with self.subTest(workspace=workspace), self.assertRaises(psycopg.errors.RaiseException):
                with self.store.transaction() as conn:
                    self.store.create_run(conn, uuid4(), workspace, "viewer", program, {},
                                          {"inputs": {}}, release_id=key)
        with self.store.transaction() as conn:
            run_id = uuid4()
            self.store.create_run(conn, run_id, self.workspace, "viewer", original, {},
                                  {"inputs": {}}, release_id=key)
        with self.assertRaises(psycopg.errors.RaiseException), self.store.transaction() as conn:
            conn.execute("UPDATE orchpact_runs SET release_id=NULL WHERE run_id=%s", (run_id,))
