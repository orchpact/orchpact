"""Operator controls and startup for an authenticated Orchpact workspace."""

from contextlib import ExitStack
import json
import os
from pathlib import Path
import signal
from threading import Thread

from .hosting import MEMBER_ROLES, SURFACES, WorkspaceAccess, https_origin
from .store import PostgresStore


def add_commands(commands):
    host = commands.add_parser("host", help="Manage a trusted shared workspace")
    operations = host.add_subparsers(dest="host_operation", required=True)
    operations.add_parser("init", help="Initialize storage in the shared workspace database")
    members = operations.add_parser("members", help="Grant or revoke workspace membership")
    actions = members.add_subparsers(dest="action", required=True)
    for name in ("grant", "revoke"):
        option = actions.add_parser(name)
        option.add_argument("--workspace", required=True)
        option.add_argument("--principal", required=True)
        if name == "grant":
            option.add_argument("--role", required=True, choices=MEMBER_ROLES)
    sessions = operations.add_parser("sessions", help="Issue login codes and revoke browser sessions")
    actions = sessions.add_subparsers(dest="action", required=True)
    for name in ("issue", "revoke", "revoke-all"):
        option = actions.add_parser(name)
        option.add_argument("--workspace", required=True)
        if name == "issue":
            option.add_argument("--principal", required=True)
            option.add_argument("--surface", required=True, choices=SURFACES)
        if name == "revoke":
            option.add_argument("--session-id", required=True)
    quota = operations.add_parser("quota", help="Set or inspect the cumulative model call limit")
    actions = quota.add_subparsers(dest="action", required=True)
    for name in ("set", "show"):
        option = actions.add_parser(name)
        option.add_argument("--workspace", required=True)
        if name == "set":
            option.add_argument("--credits", required=True, type=int)

    serve = commands.add_parser("serve", help="Run a shared workspace behind a TLS reverse proxy")
    serve.add_argument("--definition", required=True, type=Path)
    serve.add_argument("--workspace", required=True)
    serve.add_argument("--author-origin", required=True)
    serve.add_argument("--app-origin", required=True)
    serve.add_argument("--author-port", default=8765, type=int)
    serve.add_argument("--app-port", default=8766, type=int)


def _store(*, require_model_quota=False):
    dsn = os.getenv("ORCHPACT_DATABASE_URL")
    if not dsn:
        raise ValueError("共享部署需要专用数据库连接 ORCHPACT_DATABASE_URL。")
    return PostgresStore(dsn, require_model_quota=require_model_quota)


def execute(options):
    store = _store()
    operation = options.host_operation
    if operation == "init":
        store.install()
        return 0
    access = WorkspaceAccess(store, options.workspace)
    if operation == "members":
        if options.action == "grant":
            access.grant(options.principal, options.role)
        else:
            access.revoke(options.principal)
        result = {"operation": options.action, "principal": options.principal}
    elif operation == "quota":
        result = access.quota(getattr(options, "credits", None))
    elif options.action == "issue":
        result = access.issue(options.principal, options.surface)
    elif options.action == "revoke":
        result = {"revoked": access.revoke_session(options.session_id)}
    else:
        result = {"revoked": access.revoke_all_sessions()}
    print(json.dumps({"workspace": options.workspace, **result}, ensure_ascii=False))
    return 0


def serve(options, definition, program):
    from .app_http import PublishedAppAPI, uses_interactions
    from .canvas import CanvasAPI, create_app_server, create_server
    from .executor import Executor
    from .releases import Releases
    from .report_form import report_form, supports_report_form
    from .workspace_models import WorkspaceModels

    author_host = https_origin(options.author_origin)[0]
    app_host = https_origin(options.app_origin)[0]
    if author_host == app_host:
        raise ValueError("作者工作台与读者应用需要使用不同的 HTTPS 主机名。")
    if any(not 0 <= port <= 65535 for port in (options.author_port, options.app_port)):
        raise ValueError("监听端口须在 0 至 65535 之间。")
    directory = os.getenv("ORCHPACT_MODEL_SECRET_DIR")
    if not directory or not Path(directory).is_absolute():
        raise ValueError("共享部署需要将 ORCHPACT_MODEL_SECRET_DIR 设置为专用目录的绝对路径。")
    store = _store(require_model_quota=True)
    access = WorkspaceAccess(store, options.workspace)
    store.install()
    if not access.ready():
        raise ValueError("共享服务启动前需要用 host quota set 设置工作空间累计模型额度。")

    models = WorkspaceModels(store, secret_dir=directory)
    executor = Executor(store, {}, models=models)
    app_id = definition["application"]["id"]
    report = supports_report_form(program) and not uses_interactions(program)
    public = PublishedAppAPI(Releases(executor), executor, workspace_id=options.workspace,
                             app_id=app_id, form=report_form,
                             form_supports=supports_report_form)
    editor = CanvasAPI(definition, executor, workspace_id=options.workspace, actor_id="unavailable",
                       app_origin=options.app_origin, can_manage_resources=False, generic_trials=not report)

    def terminate(*_):
        raise KeyboardInterrupt

    previous = signal.signal(signal.SIGTERM, terminate)
    try:
        with ExitStack() as stack:
            app = stack.enter_context(create_app_server(public, port=options.app_port,
                                                         access=access, origin=options.app_origin))
            author = stack.enter_context(create_server(editor, port=options.author_port, app_origin=options.app_origin,
                                                       access=access, origin=options.author_origin))
            reader = Thread(target=app.serve_forever, daemon=True)
            reader.start()
            stack.callback(reader.join)
            stack.callback(app.shutdown)
            print(f"Author upstream 127.0.0.1:{author.server_port} → {options.author_origin}", flush=True)
            print(f"App upstream 127.0.0.1:{app.server_port} → {options.app_origin}", flush=True)
            author.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        signal.signal(signal.SIGTERM, previous)
    return 0
