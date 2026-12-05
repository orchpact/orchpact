"""An isolated recovery drill for the database and every frozen model key."""

import json
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import psycopg
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from orchpact.compiler import compile_workflow
from legacy_host import LegacyExecutor as Executor
from orchpact.recovery import backup, restore
from orchpact.releases import Releases
from orchpact.store import PostgresStore
from orchpact.workspace_models import WorkspaceModels
from pg_cluster import isolated_postgres
from workspace_model_fixture import report_model


class PairedRecoveryTests(unittest.TestCase):
    def test_recover_a_wait_and_old_model_version_from_a_paired_backup(self):
        missing = [name for name in ("pg_dump", "pg_restore") if not shutil.which(name)]
        if missing:
            message = f"Paired recovery requires {' and '.join(missing)} on PATH"
            if os.getenv("ORCHPACT_REQUIRE_POSTGRES") == "1":
                self.fail(message)
            self.skipTest(message)

        dsn = self.enterContext(isolated_postgres(legacy_metering=True))
        remote = self.enterContext(report_model())
        temp = Path(self.enterContext(TemporaryDirectory()))
        store = PostgresStore(dsn)
        store.install()
        old_dir, new_dir, archive = [temp / name for name in ("live", "restored", "backup")]
        identity = {"workspace_id": "recovery-test", "actor_id": "reader"}
        models = WorkspaceModels(store, old_dir)
        models.configure("recovery-test", endpoint=remote.endpoint, model="original", api_key="offline-old-key")
        sample = Path(__file__).resolve().parents[1] / "tests/fixtures/workflows/report-assistant/workflow.json"
        definition = json.loads(sample.read_bytes())
        program = compile_workflow(definition)
        engine = Executor(store, {}, models=models)
        release = Releases(engine).publish(definition, program["program_sha256"], workspace_id="recovery-test")
        app = (release["app_id"], release["version"])
        inputs = {"topic": "恢复演练", "material": "模拟资料", "format": "text"}
        preview = Releases(engine).start(*app, inputs, **identity, request_key="first")
        models.configure("recovery-test", endpoint=remote.endpoint, model="updated", api_key="offline-new-key")

        target = "orchpact_restore_test"
        with psycopg.connect(dsn, autocommit=True) as conn:
            conn.execute("CREATE DATABASE orchpact_restore_test")
        target_dsn = make_conninfo(dsn, dbname=target)
        params = conninfo_to_dict(dsn)
        pg_env = {"PG" + name.upper(): params[name] for name in ("host", "port", "user", "password") if name in params}
        service_file = temp / "services.conf"
        service_file.touch(mode=0o600)
        service_file.write_text(f"[rehearsal]\ndbname={target}\n", encoding="utf-8")
        self.enterContext(patch.dict(os.environ, {key: value for key, value in os.environ.items()
                                                  if not key.startswith("PG")}, clear=True))
        with patch.dict(os.environ, {**pg_env, "PGDATABASE": params["dbname"]}):
            self.assertEqual(backup(archive, old_dir), 2)
            with self.assertRaisesRegex(ValueError, "empty PostgreSQL database"):
                restore(archive, temp / "would-overwrite")

        with patch.dict(os.environ, {**pg_env, "PGSERVICE": "rehearsal", "PGSERVICEFILE": str(service_file)}):
            manifest = archive / "manifest.json"
            original = manifest.read_bytes()
            manifest.write_bytes(b"{}")
            with self.assertRaisesRegex(ValueError, "do not match"):
                restore(archive, new_dir)
            self.assertFalse(new_dir.exists())
            manifest.write_bytes(original)
            self.assertEqual(restore(archive, new_dir), 2)

        restored_store = PostgresStore(target_dsn)
        restored_store.install()
        restored = Releases(Executor(restored_store, {}, models=WorkspaceModels(restored_store, new_dir)))
        self.assertEqual(restored.get(*app, workspace_id="recovery-test")["program"], program)
        self.assertEqual(restored.get_run(*app, preview["run_id"], **identity), preview)
        self.assertEqual(restored.start(*app, inputs, **identity, request_key="first"), preview)
        self.assertEqual(len(remote.calls), 1)
        revised = restored.submit(*app, preview["run_id"], {"binding": preview["binding"], "kind": "revise",
                                                            "fields": {"note": "核对恢复记录"}},
                                  channel="form", request_key="revision", **identity)
        accepted = restored.submit(*app, preview["run_id"], {"binding": revised["binding"], "kind": "confirm", "fields": {}},
                                   channel="explicit_confirmation", request_key="final", **identity)
        self.assertEqual(accepted["candidate"], revised["candidate"])
        self.assertEqual([(stage, model) for stage, model, *_ in remote.calls],
                         [("draft", "original"), ("revise", "original")])
