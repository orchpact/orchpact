"""A host installation and a workspace grant are separate in the running report canvas."""

from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
from runpy import run_path
import unittest
from unittest.mock import patch
from uuid import uuid4

from orchpact.__main__ import main
from orchpact.bindings import OfflineBinding
from orchpact.canvas import CanvasAPI
from orchpact.executor import ExecutionError
from legacy_host import LegacyExecutor as Executor
from orchpact.plugins import PluginCatalog, PluginError
from orchpact.store import PostgresStore
from orchpact.workspace_plugins import WorkspacePlugins
from pg_cluster import isolated_postgres
from plugin_fixture import installed_word


EXAMPLE = Path(__file__).resolve().parents[1] / "tests/fixtures/workflows" / "report-assistant"
INPUTS = {"topic": "春季发布", "material": "首轮试用完成。"}


class WorkspacePluginTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dsn = cls.enterClassContext(isolated_postgres())
        PostgresStore(cls.dsn).install()

    def setUp(self):
        self.workspace = str(uuid4())
        self.source = json.loads((EXAMPLE / "workflow.json").read_bytes())
        writer = run_path(str(EXAMPLE / "offline_bindings.py"))["offline_bindings"]()["writer"]
        self.calls = []

        def record(*, prompt, args):
            self.calls.append(args)
            return writer.invoke(prompt=prompt, args=args)

        self.writer = OfflineBinding(writer.interface, writer.implementation_id, record)

    def canvas(self, paths, *, workspace=None):
        store = PostgresStore(self.dsn)
        plugins = WorkspacePlugins(store, PluginCatalog(paths=paths))
        engine = Executor(store, {"writer": self.writer}, plugins=plugins)
        return CanvasAPI(self.source, engine, workspace_id=workspace or self.workspace, actor_id="editor")

    def start(self, api, fmt):
        receipt = api.dispatch("POST", "/api/compile", {"definition": self.source})
        return api.dispatch("POST", "/api/runs", {
            "definition": self.source, "program_sha256": receipt["program_sha256"], "inputs": {**INPUTS, "format": fmt},
        })

    def confirm(self, api, preview):
        self.assertEqual(preview["status"], "waiting")
        result = api.dispatch("POST", f"/api/runs/{preview['run_id']}/confirm", {
            "kind": "confirm", "fields": {}, "binding": preview["binding"], "request_key": "confirm",
        })
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["candidate"], preview["candidate"])
        return result

    def assert_missing_before_drafting(self, api, alias, *, expected_runs):
        calls = len(self.calls)
        with self.assertRaises(ExecutionError) as rejected:
            self.start(api, "docx")
        self.assertEqual(rejected.exception.code, "binding_unavailable")
        self.assertIn(alias, str(rejected.exception))
        self.assertEqual(len(self.calls), calls)
        with PostgresStore(self.dsn).transaction() as conn:
            row = conn.execute("SELECT count(*) AS n FROM orchpact_runs WHERE workspace_id = %s",
                               (api.identity["workspace_id"],)).fetchone()
        self.assertEqual(row["n"], expected_runs)

    def test_install_then_workspace_bind_and_restart(self):
        empty = self.canvas([])
        catalog = empty.dispatch("GET", "/api/plugins")
        self.assertEqual(catalog["plugins"], [])
        self.assertEqual(catalog["resources"]["word"]["status"], "unbound")
        with self.assertRaises(PluginError):
            empty.dispatch("POST", "/api/plugins/bind", {"alias": "word", "plugin_id": "word-export"})
        self.assert_missing_before_drafting(empty, "word", expected_runs=0)
        self.assertEqual(self.calls, [])

        with installed_word() as target:
            host = self.canvas([target])
            catalog = host.dispatch("GET", "/api/workflow")["catalog"]
            provider = next(p for p in catalog["plugins"] if p["id"] == "word-export")
            self.assertEqual((provider["id"], provider["bindings"]), ("word-export", []))
            self.assertEqual(catalog["resources"]["word"]["status"], "unbound")
            self.assert_missing_before_drafting(host, "word", expected_runs=0)
            self.assertEqual(self.calls, [])
            for api in (empty, host):
                text = self.confirm(api, self.start(api, "text"))["candidate"]
                self.assertEqual((text["tag"], text["payload"]), ("text", text["source"]["value"]["body"]))

            bound = host.dispatch("POST", "/api/plugins/bind", {"alias": "word", "plugin_id": "word-export"})
            self.assertEqual(bound["plugins"][0]["bindings"], ["word"])
            self.assertEqual(bound["resources"]["word"]["status"], "bound")
            preview = self.start(host, "docx")
            self.assertEqual(preview["candidate"]["tag"], "docx")
            self.assertEqual(preview["preview_paragraphs"][0], preview["candidate"]["source"]["value"]["title"])

            other = self.canvas([target], workspace=str(uuid4()))
            self.assertEqual(other.dispatch("GET", "/api/plugins")["plugins"][0]["bindings"], [])
            self.assert_missing_before_drafting(other, "word", expected_runs=0)
            with self.assertRaises(ExecutionError) as hidden:
                other.dispatch("GET", f"/api/runs/{preview['run_id']}")
            self.assertEqual(hidden.exception.code, "not_found")

            restarted = self.canvas([target])
            self.assertEqual(restarted.dispatch("GET", "/api/plugins"), bound)
            recovered = restarted.dispatch("GET", f"/api/runs/{preview['run_id']}")
            self.assertEqual(recovered, preview)
            self.confirm(restarted, recovered)
            self.assertEqual(len(self.calls), 3)

    def test_cli_grant_for_custom_alias_runs_edited_connection(self):
        alias = "board_packet"
        self.source["resources"][alias] = self.source["resources"].pop("word")
        workflow = self.source["workflows"]["report@3"]
        workflow["inputs"]["format"]["requires"]["docx"] = alias
        render = workflow["nodes"]["render"]["CALL"]
        render["target"] = alias
        render["args"]["title"] = "$in.topic"

        with installed_word() as target:
            # Keep host discovery confined to the real wheel installed by this test.
            catalog = PluginCatalog(paths=[target])
            with patch("orchpact.plugin_cli.PluginCatalog", return_value=catalog), \
                 patch.dict(os.environ, ORCHPACT_DATABASE_URL=self.dsn):
                def cli(*args):
                    with redirect_stdout(StringIO()) as output:
                        self.assertEqual(main(["plugins", *args]), 0)
                    return json.loads(output.getvalue())

                self.assertEqual({item["id"] for item in cli("list")}, {"word-export", "word-template"})
                grant = cli("bind", "word-export", "--workspace", self.workspace, "--as", alias)
                self.assertEqual(grant["alias"], alias)
                listing = cli("list", "--workspace", self.workspace)
                self.assertEqual(listing["plugins"][0]["bindings"], [alias])
                api = self.canvas([target])
                preview = self.start(api, "docx")
                draft = preview["candidate"]["source"]["value"]
                self.assertNotEqual(draft["title"], INPUTS["topic"])
                self.assertEqual(preview["preview_paragraphs"], [INPUTS["topic"], *draft["body"].splitlines()])
                self.confirm(api, preview)
                with PostgresStore(self.dsn).transaction() as conn:
                    run = conn.execute("SELECT bindings FROM orchpact_runs WHERE run_id = %s",
                                       (preview["run_id"],)).fetchone()
                    self.assertEqual(run["bindings"][alias]["implementation_id"], grant["implementation_id"])
                self.assertEqual(cli("unbind", "--workspace", self.workspace, "--as", alias), {"removed": True})
                self.assert_missing_before_drafting(api, alias, expected_runs=1)
