"""Exercise the checked-in meeting workflow with an installed wheel and a loopback model."""

import json
from pathlib import Path
import unittest

from orchpact.compiler import compile_workflow
from orchpact.executor import ExecutionError
from legacy_host import LegacyExecutor as Executor
from orchpact.flowfile_reader import parse
from orchpact.plugins import PluginCatalog
from orchpact.store import PostgresStore
from orchpact.workspace_plugins import WorkspacePlugins
from pg_cluster import isolated_postgres
from plugin_fixture import installed_plugin
from workspace_model_fixture import report_model


SOURCE = Path(__file__).resolve().parents[1] / "tests/fixtures/workflows/meeting-actions/workflow.json"
TRANSCRIPT = "周禾负责整理回访记录。发送行动清单的人选尚待确认。"


class MeetingActionsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dsn = cls.enterClassContext(isolated_postgres(legacy_metering=True))
        PostgresStore(cls.dsn).install()
        cls.site = cls.enterClassContext(installed_plugin("action-owner-check"))

    def setUp(self):
        self.identity = {"workspace_id": self.id(), "actor_id": "editor"}
        self.source = json.loads(SOURCE.read_bytes())
        self.model = self.enterContext(report_model())
        self.engine = self.new_executor()
        self.engine.models.configure(self.id(), endpoint=self.model.endpoint, model="local")
        self.engine.plugins.bind(self.id(), "owners", "action-owner-check", definition=self.source)

    def new_executor(self):
        store = PostgresStore(self.dsn)
        plugins = WorkspacePlugins(store, PluginCatalog(paths=[self.site]))
        return Executor(store, {}, plugins=plugins)

    def start(self):
        return self.engine.start(compile_workflow(self.source), {"transcript": TRANSCRIPT},
                                 request_key="initial", **self.identity)

    def revise(self, view, note, key):
        return self.engine.submit(view["run_id"], {"kind": "revise", "binding": view["binding"], "fields": {"note": note}},
                                  request_key=key, channel="form", **self.identity)

    def test_recheck_each_revision_and_resume_the_exact_wait_after_restart(self):
        first = self.start()
        self.assertEqual(first["status"], "waiting")
        self.assertIn("负责人：待定", first["candidate"]["payload"])
        self.assertEqual(self.start(), first)

        self.engine = self.new_executor()
        self.assertEqual(self.engine.get(first["run_id"], **self.identity), first)
        second = self.revise(first, "人选仍待确认", "correction-1")
        self.assertEqual(second["status"], "waiting")
        self.assertEqual(second["candidate"]["payload"], first["candidate"]["payload"])
        self.assertEqual(second["candidate"]["source"]["derived_from"], first["binding"]["source_revision"])
        self.assertNotEqual(first["binding"]["wait_id"], second["binding"]["wait_id"])
        with self.assertRaises(ExecutionError) as stale:
            self.revise(first, "由林青负责", "late-correction")
        self.assertEqual(stale.exception.code, "stale_binding")
        self.assertEqual(self.revise(first, "人选仍待确认", "correction-1"), second)

        self.engine = self.new_executor()
        done = self.revise(second, "由林青负责发送行动清单", "correction-2")
        self.assertEqual(done["status"], "completed")
        self.assertNotIn("acceptance", done)
        self.assertEqual(done["result"], second["candidate"]["payload"].replace("待定", "林青"))
        self.assertEqual(self.revise(second, "由林青负责发送行动清单", "correction-2"), done)
        self.assertEqual([call[0] for call in self.model.calls], ["extract-actions", "correct-actions", "correct-actions"])
        self.assertEqual(self.model.calls[-1][2], {"transcript": TRANSCRIPT, "original": second["candidate"]["payload"],
                                                 "note": "由林青负责发送行动清单"})

    def test_exhausted_budget_keeps_the_last_wait_and_avoids_an_extra_model_call(self):
        self.source["budget"]["max_credits"] = 2
        first = self.start()
        second = self.revise(first, "还在沟通中", "correction-1")
        with self.assertRaises(ExecutionError) as exhausted:
            self.revise(second, "由林青负责发送行动清单", "correction-2")
        self.assertEqual(exhausted.exception.code, "budget_exceeded")
        self.assertEqual(self.engine.get(second["run_id"], **self.identity), second)
        self.assertEqual(len(self.model.calls), 2)

    def test_portable_file_runs_with_local_bindings_and_reopens_its_wait(self):
        self.source = parse(SOURCE.with_name("meeting-actions.orchflow").read_text(encoding="utf-8"))
        draft = self.start()
        self.engine = self.new_executor()
        self.assertEqual(self.engine.get(draft["run_id"], **self.identity), draft)
        delivered = self.revise(draft, "由林青负责发送行动清单", "portable-correction")
        self.assertEqual(delivered["status"], "completed")
        self.assertIn("负责人：林青", delivered["result"])
