"""Open a clean editor and use the four installed report providers through a real browser."""
from base64 import b64decode
from contextlib import ExitStack
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from orchpact.app_http import PublishedAppAPI
from orchpact.canvas import CanvasAPI, create_app_server, create_server
from orchpact.executor import Executor
from orchpact.flowfile_reader import parse
from orchpact.plugins import PluginCatalog
from orchpact.releases import Releases
from orchpact.store import PostgresStore
from orchpact.workspace_models import WorkspaceModels
from orchpact.workflow_libraries import WorkflowLibraries
from orchpact.workspace_plugins import WorkspacePlugins
from pg_cluster import isolated_postgres
from plugin_fixture import installed_plugin
from test_application_http import listening
from workspace_model_fixture import report_model


ROOT = Path(__file__).resolve().parents[1]


def main():
    with ExitStack() as stack:
        store = PostgresStore(stack.enter_context(isolated_postgres()))
        store.install()
        WorkflowLibraries(store, "browser").install(parse("""orchflow 1
plugin text-kit@1 { exports = { copy = copy@1 } }
flow copy@1 {
  inputs = { text = Text } output = Text effects = { allow = [read.args] } entry = done
  node done { RETURN $in.text }
}
"""))
        sites = [stack.enter_context(installed_plugin(name)) for name in
                 ("text-model", "field-rules", "local-inbox", "word-export")]
        catalog = PluginCatalog(paths=sites)
        model = stack.enter_context(report_model())
        temp = Path(stack.enter_context(TemporaryDirectory()))
        template = temp / "report.docx"
        template.write_bytes(b64decode(catalog.get("word-export").binding.invoke(
            prompt=None, args={"title": "交付 {{title}}", "body": "{{body}}"})["data"]))
        engine = Executor(store, {}, models=WorkspaceModels(store, secret_dir=temp),
                          plugins=WorkspacePlugins(store, catalog))
        public = PublishedAppAPI(Releases(engine), engine, workspace_id="browser", app_id=None, form=None)
        port = stack.enter_context(listening(create_app_server(public, port=0)))
        origin = f"http://127.0.0.1:{port}"
        editor = CanvasAPI(None, engine, workspace_id="browser", actor_id="author", app_origin=origin)
        author = stack.enter_context(listening(create_server(editor, port=0, app_origin=origin)))
        subprocess.run(["node", "frontend/test/browser-report-plugins.mjs"], cwd=ROOT, check=True, timeout=150,
                       env=dict(os.environ, CANVAS_URL=f"http://127.0.0.1:{author}/", MODEL_URL=model.endpoint,
                                TEMPLATE_PATH=str(template), REPORT_PATH=str(ROOT / "tests/fixtures/report-assistant/report-assistant.orchflow")))
        if len(model.calls) != 3:
            raise AssertionError(f"Expected a text draft, a Word draft and a revision; observed {len(model.calls)} model calls")


if __name__ == "__main__":
    main()
