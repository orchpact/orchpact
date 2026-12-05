"""Use the real workspace adapter through loopback HTTP and an isolated PostgreSQL database."""

import json
from pathlib import Path
from runpy import run_path
from tempfile import TemporaryDirectory
import unittest

from orchpact.app_http import PublishedAppAPI
from orchpact.canvas import CanvasAPI
from orchpact.compiler import compile_workflow
from legacy_host import LegacyExecutor as Executor
from orchpact.plugins import PluginCatalog
from orchpact.releases import Releases
from orchpact.store import PostgresStore
from orchpact.workspace_models import WorkspaceModels
from orchpact.workspace_plugins import WorkspacePlugins
from pg_cluster import isolated_postgres
from workspace_model_fixture import report_model

EXAMPLE = Path(__file__).resolve().parents[1] / "tests/fixtures/workflows" / "report-assistant"


class WorkspaceReportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dsn = cls.enterClassContext(isolated_postgres(legacy_metering=True))
        PostgresStore(cls.dsn).install()

    def setUp(self):
        self.remote = self.enterContext(report_model())
        self.secret_dir = self.enterContext(TemporaryDirectory())
        self.source = json.loads((EXAMPLE / "workflow.json").read_bytes())
        self.workspace = self.id()
        self.canvas, self.public = self.services()

    def services(self):
        store = PostgresStore(self.dsn)
        models = WorkspaceModels(store, self.secret_dir)
        writer = run_path(str(EXAMPLE / "offline_bindings.py"))["offline_bindings"]()
        executor = Executor(store, writer, models=models, plugins=WorkspacePlugins(store, PluginCatalog(paths=[])))
        canvas = CanvasAPI(self.source, executor, workspace_id=self.workspace, actor_id="editor",
                           author_model=run_path(str(EXAMPLE / "author_model.py"))["offline_author_model"]())
        public = PublishedAppAPI(Releases(executor), executor, workspace_id=self.workspace, app_id="report-assistant",
                                 form=run_path(str(EXAMPLE / "application.py"))["report_form"])
        return canvas, public

    def test_one_connection_from_language_to_outline_draft_revision_and_delivery(self):
        self.assertFalse(self.canvas.dispatch("GET", "/api/model")["configured"])
        saved = self.canvas.dispatch("POST", "/api/model", {
            "endpoint": self.remote.endpoint, "model": "fixture-report", "api_key": "offline-test-key",
        })
        self.assertTrue(saved["has_api_key"])
        self.assertNotIn("offline-test-key", json.dumps(saved))
        self.canvas, self.public = self.services()
        self.assertEqual(self.canvas.dispatch("GET", "/api/workflow")["parser"]["mode"], "configured")
        parse = {"description": "先列提纲，再按提纲写报告", "definition": self.source, "request_key": "author-1"}
        proposal = self.canvas.dispatch("POST", "/api/parse", parse)
        self.assertEqual(proposal["diagnostics"], [])
        self.assertEqual(self.canvas.dispatch("POST", "/api/parse", parse), proposal)
        self.assertEqual(self.canvas.dispatch("GET", "/api/releases"), {"releases": []})
        with PostgresStore(self.dsn).transaction() as conn:
            self.assertEqual(conn.execute("SELECT count(*) AS n FROM orchpact_runs WHERE workspace_id=%s",
                                          (self.workspace,)).fetchone()["n"], 0)
        work = proposal["definition"]
        writing = work["workflows"]["write@2"]["nodes"]
        self.assertEqual(writing["outline"]["next"], {"to": "compose", "args": {"outline": "$out.points"}})
        self.assertEqual(writing["compose"]["CALL"]["args"]["outline"], "$outline")
        self.assertEqual(self.canvas.dispatch("POST", "/api/compile", {"definition": work})["program_sha256"],
                         compile_workflow(work)["program_sha256"])
        # The editor's explicit publication is the first command that creates a release.
        release = self.canvas.dispatch("POST", "/api/releases", {
            "definition": work, "program_sha256": proposal["program_sha256"],
        })
        self.assertEqual(release["version"], 1)
        route = "/api/apps/report-assistant/v/1/runs"
        start = {"inputs": {"topic": "进展", "material": "接口联调已完成", "format": "text"}, "request_key": "start-1"}
        preview = self.public.dispatch("POST", route, start, actor_id="reader")
        self.assertEqual(self.public.dispatch("POST", route, start, actor_id="reader"), preview)
        author, outline, draft = self.remote.calls
        self.assertEqual([c[0] for c in (author, outline, draft)], ["author", "outline", "draft"])
        actual_outline = json.loads(outline[3])["points"]
        self.assertEqual(draft[2]["outline"], actual_outline)
        self.assertIn(actual_outline, preview["candidate"]["payload"])
        # Reconfiguring the workspace while this candidate is waiting must not silently replace its writer.
        self.canvas.dispatch("POST", "/api/model", {"endpoint": self.remote.endpoint, "model": "next-model"})
        self.canvas, self.public = self.services()
        url = route + "/" + preview["run_id"]
        revise = {"kind": "revise", "fields": {"note": "列出风险"}, "binding": preview["binding"], "request_key": "revision-1"}
        revised = self.public.dispatch("POST", url + "/actions", revise, actor_id="reader")
        self.assertEqual(self.public.dispatch("POST", url + "/actions", revise, actor_id="reader"), revised)
        last = self.remote.calls[-1]
        self.assertEqual(last[2]["body"], preview["candidate"]["payload"])
        self.assertEqual(last[2]["note"], "列出风险")
        self.assertIn("列出风险", revised["candidate"]["payload"])
        self.assertEqual(revised["candidate"]["source"]["derived_from"], preview["binding"]["source_revision"])
        final = self.public.dispatch("POST", url + "/confirm", {"kind": "confirm", "fields": {},
                    "binding": revised["binding"], "request_key": "confirm-1"}, actor_id="reader")
        self.assertEqual(final["candidate"], revised["candidate"])
        self.assertEqual([(stage, model) for stage, model, _, _ in self.remote.calls],
                         [(s, "fixture-report") for s in ("author", "outline", "draft", "revise")])
        new_run = self.public.dispatch("POST", route, {**start, "request_key": "start-2"}, actor_id="reader")
        self.assertNotEqual(new_run["run_id"], preview["run_id"])
        self.assertEqual([(stage, model) for stage, model, _, _ in self.remote.calls[4:]],
                         [("outline", "fixture-report"), ("draft", "fixture-report")])
        # Releasing the same instructions with a different binding creates a separate version.
        second = self.canvas.dispatch("POST", "/api/releases", {
            "definition": work, "program_sha256": proposal["program_sha256"],
        })
        self.assertEqual(second["version"], 2)
        self.public.dispatch("POST", route.replace("/v/1/", "/v/2/"), {**start, "request_key": "start-3"},
                             actor_id="reader")
        self.assertEqual([(stage, model) for stage, model, _, _ in self.remote.calls[6:]],
                         [("outline", "next-model"), ("draft", "next-model")])
