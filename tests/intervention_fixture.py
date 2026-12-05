"""A disposable generic authoring and publication host with the app's real installed Word wheel."""

from contextlib import contextmanager, ExitStack
import json
from pathlib import Path

from orchpact.app_http import PublishedAppAPI
from orchpact.bindings import OfflineBinding
from orchpact.canvas import CanvasAPI
from legacy_host import LegacyExecutor as Executor
from orchpact.plugins import PluginCatalog
from orchpact.releases import Releases
from orchpact.store import PostgresStore
from orchpact.workspace_plugins import WorkspacePlugins
from pg_cluster import isolated_postgres
from plugin_fixture import installed_plugin

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "tests/fixtures/workflows/doc08-review"
APP = "doc08-review"
ROLE = "recovery_reviewer"
AUTHOR = "/api/applications/" + APP


@contextmanager
def doc08_host(workspace="report-demo"):
    with ExitStack() as stack:
        dsn = stack.enter_context(isolated_postgres(legacy_metering=True))
        site = stack.enter_context(installed_plugin("doc08-word", source_dir=EXAMPLE / "word-plugin"))
        store = PostgresStore(dsn)
        store.install()
        provider = OfflineBinding("core.text", "test-request@1", lambda *, prompt, args: {
            "message": f'请补交{args["project"]}的演练记录、恢复结果和证据编号。'})
        engine = Executor(store, {"writer": provider}, plugins=WorkspacePlugins(store, PluginCatalog(paths=[site])))
        builtin = json.loads((ROOT / "tests/fixtures/workflows/report-assistant/workflow.json").read_bytes())
        editor = CanvasAPI(builtin, engine, workspace_id=workspace, actor_id="local-owner")
        definition = editor.dispatch("POST", "/api/applications/import", {
            "id": APP, "document": (EXAMPLE / (APP + ".orchflow")).read_text(encoding="utf-8")})["definition"]
        editor.dispatch("POST", AUTHOR + "/plugins/bind", {"alias": "recovery_word", "plugin_id": "doc08-word"})
        public = PublishedAppAPI(Releases(engine), engine, workspace_id=workspace,
                                 app_id=builtin["application"]["id"], form=lambda *args: {})
        yield dsn, store, editor, public, definition


def publish_trial(editor, definition):
    digest = editor.dispatch("POST", AUTHOR + "/compile", {"definition": definition})["program_sha256"]
    trial = editor.dispatch("POST", AUTHOR + "/runs", {"definition": definition, "program_sha256": digest,
                                                        "inputs": {"project": "发布前试运行"}})
    return editor.dispatch("POST", AUTHOR + "/trials/" + trial["run_id"] + "/publish",
                           {"confirmed": True, "program_sha256": digest})
