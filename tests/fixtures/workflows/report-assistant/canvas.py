"""Open the report assistant in the local workflow canvas."""
import argparse
from contextlib import ExitStack
import json
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import signal

from application import report_form, supports_report_form
from author_model import offline_author_model
from offline_bindings import offline_bindings

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from legacy_host import LegacyExecutor as Executor
from orchpact.app_http import PublishedAppAPI
from orchpact.canvas import CanvasAPI, create_app_server, create_server
from orchpact.releases import Releases
from dev_postgres import docker_postgres
from orchpact.store import PostgresStore
from orchpact.workspace_models import WorkspaceModels


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--app-port", type=int, help="Port for published applications (default: canvas port + 1; 0: automatic)")
    parser.add_argument("--temporary-postgres", metavar="IMAGE",
                        help="Use a disposable PostgreSQL container from a locally cached image.")
    args = parser.parse_args()
    dsn = os.environ.get("ORCHPACT_DEMO_DATABASE_URL")
    if not args.temporary_postgres and not dsn:
        parser.error("set ORCHPACT_DEMO_DATABASE_URL to a dedicated demo database or pass --temporary-postgres IMAGE")
    definition = json.loads(Path(__file__).with_name("workflow.json").read_text(encoding="utf-8"))

    def terminate(*_):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, terminate)
    try:
        with ExitStack() as stack:
            secrets_dir = os.environ.get("ORCHPACT_MODEL_SECRET_DIR")
            if args.temporary_postgres:
                dsn = stack.enter_context(docker_postgres(args.temporary_postgres))
                if not secrets_dir:
                    secrets_dir = stack.enter_context(TemporaryDirectory(prefix="orchpact-model-secrets-"))
            if not secrets_dir:
                secrets_dir = Path(__file__).resolve().parents[4] / "runtime/model-secrets"
            store = PostgresStore(dsn)
            store.install()
            workspace = "report-demo"
            executor = Executor(store, offline_bindings(), models=WorkspaceModels(store, secret_dir=secrets_dir))
            generic = Executor(store, {}, models=executor.models, plugins=executor.plugins)
            public = PublishedAppAPI(Releases(executor), executor, workspace_id=workspace,
                                     app_id=definition["application"]["id"], form=report_form, generic_executor=generic,
                                     form_supports=supports_report_form)
            port = args.app_port if args.app_port is not None else (args.port + 1 if args.port else 0)
            app_server = stack.enter_context(create_app_server(public, port=port))
            origin = f"http://127.0.0.1:{app_server.server_port}"
            api = CanvasAPI(definition, executor, workspace_id=workspace, actor_id="local-owner", app_origin=origin,
                            author_model=offline_author_model(), generic_executor=generic, generic_trials=True)
            server = stack.enter_context(create_server(api, port=args.port, app_origin=origin))
            thread = Thread(target=app_server.serve_forever, daemon=True)
            thread.start()
            stack.callback(thread.join)
            stack.callback(app_server.shutdown)
            print(f"Orchpact canvas: http://127.0.0.1:{server.server_port}/", flush=True)
            print(f"Published applications: {origin}/apps/", flush=True)
            server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
