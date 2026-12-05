"""Loopback author and reader listeners for workspace applications."""

from functools import partial
from hashlib import sha256
from html import escape
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import re
import secrets
from urllib.parse import parse_qs, unquote, urlsplit

from .app_http import APP_PAGE, RequestError, fields, offered_actions, review_command, view_result
from .applications import Applications, core_resources
from .bindings import OfflineBinding
from .releases import Releases
from .workflow_parser import parse_workflow, validate_resource_contract
from .compiler import CompileError, compilation_receipt, compile_workflow
from .flowfile_reader import MAX_BYTES as FLOWFILE_LIMIT
from .flowfile_writer import render as render_flowfile
from .machine import ExecutionError
from .plugins import PluginError
from .model_calls import authoring_binding
from .workspace_models import ModelError
from .schema import IDENT, NAME, PINNED
from .shared_http import SharedAccess
from .web_assets import assets


ASSETS = {
    "app.js": "text/javascript; charset=utf-8",
    "app.css": "text/css; charset=utf-8",
    "logo.svg": "image/svg+xml",
    "logo-dark.svg": "image/svg+xml",
    "icon.svg": "image/svg+xml",
    "LICENSES.txt": "text/plain; charset=utf-8",
}
RUN_PATH = re.compile(r"/api/runs/([a-fA-F0-9-]{36})(/actions|/confirm)?")
TRACE_PATH = re.compile(r"/api/runs/([a-fA-F0-9-]{36})/trace/([^/]+)/([^/]+)")
TRIAL_DETAIL_PATH = re.compile(r"/api/trials/([a-fA-F0-9-]{36})/(inputs|nodes)")
TRIAL_PUBLISH_PATH = re.compile(r"/api/trials/([a-fA-F0-9-]{36})/publish")
TRIAL_EXPORT_PATH = re.compile(r"/api/trials/([a-fA-F0-9-]{36})/export")
AUTHOR_APP_PATH = re.compile(rf"/api/applications/({NAME})/([a-z][^?]*)")
BODY_LIMIT = 2 * 1024 * 1024
RUN_BODY_LIMIT = 32 * 1024 * 1024  # Starts can include base64 file data and a trial definition.


class CanvasAPI:
    def __init__(self, definition, executor, *, workspace_id, actor_id, app_origin="", author_model=None,
                 generic_executor=None, can_manage_resources=True, generic_trials=False):
        self.definition = definition
        self.executor = executor
        self.releases = Releases(executor)
        self.app_origin = app_origin
        self.author_model = author_model
        self.identity = {"workspace_id": workspace_id, "actor_id": actor_id}
        self.generic_executor = generic_executor or executor
        self.can_manage_resources = can_manage_resources
        self.generic_trials = generic_trials
        self.applications = Applications(executor.store, workspace_id, actor_id,
                                         definition["application"]["id"] if definition else None,
                                         validate_models=executor.validate_new_definition)
        self.draft_revision = None

    def for_member(self, actor_id, role):
        return CanvasAPI(self.definition, self.executor, workspace_id=self.identity["workspace_id"],
                         actor_id=actor_id, app_origin=self.app_origin, author_model=self.author_model,
                         generic_executor=self.generic_executor, can_manage_resources=role == "admin",
                         generic_trials=self.generic_trials)

    def _view(self, response):
        response = view_result(self.executor, self.identity, response)
        if (self.generic_trials or self.draft_revision is not None) and response.get("status") == "waiting":
            return {**response, "actions": offered_actions(response, self._trial_actions(response["run_id"]))}
        return response

    def _trial_actions(self, run_id):
        # Review contracts are read from the owner's immutable run, even after the draft changes.
        return self.executor.trial_actions(run_id, **self.identity, app_id=self.definition["application"]["id"])

    def _link(self, release):
        return {**release, "url": f"{self.app_origin}/apps/{release['app_id']}/v/{release['version']}"}

    def _resource_baseline(self):
        if self.draft_revision is None and self.definition is not None:
            return self.definition
        legacy = core_resources()
        return {"resources": {name: spec for name, spec in legacy.items()
                              if self.definition and self.definition["resources"].get(name) == spec}, "types": {}}

    def _catalog(self):
        return self.executor.plugins.describe(self.identity["workspace_id"], self._resource_baseline())

    def _check_resources(self, source, *, check_new_models=True):
        # Contracts shipped with the app remain compilable offline. Only new workspace aliases
        # require a catalog lookup; start always checks the binding of the selected partition.
        if not isinstance(source, dict) or not isinstance(source.get("application"), dict) or (
                source["application"].get("id") != self.definition["application"]["id"]):
            raise RequestError(400, "请选择当前应用的工作流。")
        # A saved author draft can be incomplete. It never grants itself a new capability.
        if check_new_models:
            self.executor.validate_new_definition(source)
        baseline = self._resource_baseline()
        resources = source.get("resources")
        needs_catalog = isinstance(resources, dict) and resources.keys() - baseline["resources"].keys()
        catalog = self._catalog() if needs_catalog else {"plugins": [], "resources": {}}
        validate_resource_contract(source, baseline, catalog, allow_unbound_optional=True)

    def dispatch(self, method, path, payload=None):
        path, _, query = path.partition("?")
        if (method, path) == ("POST", "/api/applications/import"):
            return self.applications.import_file(payload)
        if path == "/api/applications":
            if method == "GET":
                return self.applications.list()
            if method == "POST":
                return self.applications.create(payload)
        selected = AUTHOR_APP_PATH.fullmatch(path)
        if selected:
            app, suffix = selected.groups()
            row = self.applications.draft(app)
            if method == "POST" and suffix == "draft":
                return self.applications.save(app, payload)
            editor = CanvasAPI(row["definition"], self.generic_executor, **self.identity, app_origin=self.app_origin,
                               can_manage_resources=self.can_manage_resources)
            editor.draft_revision = row["revision"]
            return editor._dispatch(method, "/api/" + suffix, query, payload)
        if self.definition is None:
            if (method, path) == ("GET", "/api/workflow"):
                return {"definition": None}
            if path not in ("/api/plugins", "/api/plugins/bind", "/api/model", "/api/libraries"):
                raise RequestError(404, "请选择工作空间应用。")
        return self._dispatch(method, path, query, payload)

    def _dispatch(self, method, path, query, payload):
        if (method, path) == ("GET", "/api/libraries"):
            from .workflow_libraries import WorkflowLibraries
            return {"libraries": WorkflowLibraries(self.executor.store, self.identity["workspace_id"]).list()}
        if (method, path) == ("POST", "/api/libraries/materialize"):
            from .workflow_libraries import WorkflowLibraries
            fields(payload, ("definition", "package", "export", "digest"))
            source = payload["definition"]
            if (not isinstance(source, dict) or not isinstance(source.get("application"), dict)
                    or source["application"].get("id") != self.definition["application"]["id"]):
                raise RequestError(400, "请选择当前应用的工作流。")
            libraries = WorkflowLibraries(self.executor.store, self.identity["workspace_id"])
            return libraries.materialize(source, package=payload["package"], export=payload["export"], digest=payload["digest"])
        if (method, path) == ("GET", "/api/trials"):
            try:
                params = parse_qs(query, keep_blank_values=True, strict_parsing=True, max_num_fields=2)
            except ValueError as error:
                raise RequestError(400, "试运行分页参数无效。") from error
            if set(params) - {"limit", "cursor"} or any(len(values) != 1 for values in params.values()):
                raise RequestError(400, "试运行分页参数无效。")
            limit = params.get("limit", ["25"])[0]
            if not re.fullmatch(r"[1-9][0-9]{0,2}", limit) or int(limit) > 100:
                raise RequestError(400, "每页可读取 1 至 100 条试运行记录。")
            return self.executor.trial_history(**self.identity, app_id=self.definition["application"]["id"],
                                               cursor=params.get("cursor", [None])[0], limit=int(limit))
        detail = TRIAL_DETAIL_PATH.fullmatch(path)
        if method == "GET" and detail:
            read = self.executor.trial_inputs if detail[2] == "inputs" else self.executor.trial_nodes
            return read(detail[1], **self.identity, app_id=self.definition["application"]["id"])
        export = TRIAL_EXPORT_PATH.fullmatch(path)
        if method == "GET" and export:
            app = self.definition["application"]["id"]
            snapshot = self.executor.trial_source(export[1], **self.identity, app_id=app)
            try:
                document = render_flowfile(snapshot["definition"])
            except ValueError as error:
                raise RequestError(422, f"此工作流无法导出为 .orchflow：{error}") from error
            return {"run_id": export[1], "program_sha256": snapshot["program_sha256"],
                    "source_kind": snapshot["source_kind"], "filename": f"{app}-{export[1]}.orchflow",
                    "document": document}
        publish_trial = TRIAL_PUBLISH_PATH.fullmatch(path)
        if method == "POST" and publish_trial:
            fields(payload, ("program_sha256", "confirmed"))
            digest = payload["program_sha256"]
            if payload["confirmed"] is not True:
                raise RequestError(400, "请先确认发布选中试运行的工作流。")
            if not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest):
                raise RequestError(400, "请选择具有完整编译摘要的试运行。")
            return self._link(self.releases.publish_trial(publish_trial[1], digest, **self.identity,
                                                          app_id=self.definition["application"]["id"]))
        if (method, path) == ("GET", "/api/workflow"):
            provider = (self.executor.authoring_model(self.definition, self.identity["workspace_id"])
                        if self.executor.models is not None else None)
            mode = "configured" if provider else None
            if not mode and self.author_model is not None:
                mode = "offline" if isinstance(self.author_model, OfflineBinding) else "configured"
            response = {"definition": self.definition, "catalog": self._catalog(),
                        "parser": {"available": mode is not None, "mode": mode}}
            if self.generic_trials:
                response["generic_trials"] = True
            if self.draft_revision is not None:
                response.update(title=self.definition["application"]["title"], revision=self.draft_revision)
            return response
        if path == "/api/model" and method in ("GET", "POST"):
            models = self.executor.models
            if models is None:
                raise RequestError(503, "宿主尚未启用工作空间模型配置。")
            workspace = self.identity["workspace_id"]
            if method == "GET":
                return models.describe(workspace)
            if not self.can_manage_resources:
                raise RequestError(403, "仅工作空间管理员可以更改模型配置。")
            fields(payload, ("endpoint", "model"), ("api_key",))
            return models.configure(workspace, **payload)
        if (method, path) == ("POST", "/api/parse"):
            fields(payload, ("description", "definition"), ("request_key",))
            source = payload["definition"]
            if (not isinstance(source, dict) or not isinstance(source.get("application"), dict)
                    or source["application"].get("id") != self.definition["application"]["id"]):
                raise RequestError(400, "请选择当前应用的工作流。")
            self.executor.validate_new_definition(source)
            configured = self.executor.authoring_model(self.definition, self.identity["workspace_id"])
            model = self.author_model
            if configured is not None:
                model = authoring_binding(self.executor.store, configured, **self.identity, request_key=payload.get("request_key"))
            if model is None:
                raise RequestError(503, "此画布尚未配置文本解析模型。")
            return parse_workflow(model, payload["description"], source, self._catalog(), baseline=self.definition)
        if (method, path) == ("GET", "/api/plugins"):
            return self._catalog()
        if (method, path) == ("POST", "/api/plugins/bind"):
            if not self.can_manage_resources:
                raise RequestError(403, "仅工作空间管理员可以绑定插件。")
            fields(payload, ("plugin_id", "alias"), ("configuration",))
            self.executor.plugins.bind(self.identity["workspace_id"], payload["alias"], payload["plugin_id"],
                                       definition=self._resource_baseline(), configuration=payload.get("configuration"))
            return self._catalog()
        if path == "/api/releases":
            app = self.definition["application"]["id"]
            workspace = self.identity["workspace_id"]
            if method == "GET":
                return {"releases": [self._link(row) for row in self.releases.list(app, workspace_id=workspace)]}
            if method == "POST":
                if self.draft_revision is not None:
                    raise RequestError(409, "请选择一次试运行并确认发布它的快照。")
                fields(payload, ("definition", "program_sha256"))
                source = payload["definition"]
                if (not isinstance(source, dict) or not isinstance(source.get("application"), dict)
                        or source["application"].get("id") != app):
                    raise RequestError(400, "只能发布当前应用。")
                self._check_resources(source)
                return self._link(self.releases.publish(source, payload["program_sha256"], workspace_id=workspace))
        if (method, path) == ("POST", "/api/compile"):
            fields(payload, ("definition",))
            self._check_resources(payload["definition"])
            return compilation_receipt(compile_workflow(payload["definition"]))
        if (method, path) == ("POST", "/api/runs/failed-start-inputs"):
            fields(payload, ("program_sha256", "request_keys"))
            digest, keys = payload["program_sha256"], payload["request_keys"]
            if (not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest)
                    or not isinstance(keys, list) or len(keys) > 32
                    or any(not isinstance(k, str) or not 0 < len(k) <= 512 or "\0" in k for k in keys)):
                raise RequestError(400, "恢复试运行需要编译摘要和本标签页的启动请求编号。")
            return self.executor.store.failed_start_inputs(**self.identity, app_id=self.definition["application"]["id"],
                                                           program_sha256=digest, request_keys=keys)
        if (method, path) == ("POST", "/api/runs"):
            fields(payload, ("definition", "program_sha256", "inputs"), ("request_key",))
            # Start checks new-resource admission after looking up an existing, recoverable request.
            self._check_resources(payload["definition"], check_new_models=False)
            try:
                result = self.executor.start_trial(payload["definition"], payload["inputs"], **self.identity,
                                                   program_sha256=payload["program_sha256"],
                                                   request_key=payload.get("request_key"))
            except ExecutionError as error:
                if error.code == "stale_compilation":
                    raise RequestError(409, str(error)) from error
                raise
            return self._view(result)

        trace = TRACE_PATH.fullmatch(path)
        if method == "GET" and trace:
            workflow, node = unquote(trace[2]), unquote(trace[3])
            if not re.fullmatch(PINNED, workflow) or not re.fullmatch(IDENT, node):
                raise RequestError(404, "未找到此试运行节点。")
            return self.executor.trial_trace(trace[1], **self.identity, app_id=self.definition["application"]["id"],
                                             workflow=workflow, node=node)

        run = RUN_PATH.fullmatch(path)
        if run and method == "GET" and not run[2]:
            self._trial_actions(run[1])
            return self._view(self.executor.get(run[1], **self.identity))
        if run and method == "POST" and run[2]:
            contract = self._trial_actions(run[1])
            generic = self.generic_trials or self.draft_revision is not None
            action, options = review_command(payload, run[2], contract if generic else None)
            return self._view(self.executor.submit(run[1], action, **options, **self.identity))
        raise RequestError(404, "未找到此资源。")


class LocalHandler(BaseHTTPRequestHandler):
    def __init__(self, *args, api, token, shared=None, **kwargs):
        self.api, self.token = api, token
        self.shared, self.member = shared, None
        super().__init__(*args, **kwargs)

    def _send(self, status, data, mime, *, headers=(), referrer_policy="no-referrer"):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", referrer_policy)
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; "
                         "img-src 'self' data: blob:; media-src 'self' blob:; object-src 'none'; frame-ancestors 'none'; "
                         "base-uri 'none'; form-action 'self'")
        for name, value in headers:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(data)

    def _json(self, status, value):
        # Preserve provider text containing isolated UTF-16 surrogates as JSON escapes.
        data = json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8", errors="backslashreplace")
        self._send(status, data, "application/json; charset=utf-8")

    def _check_origin(self):
        if self.shared is not None:
            self.shared.check_origin(self)
            return
        port = self.server.server_port
        host = self.headers.get("Host", "")
        if host not in (f"127.0.0.1:{port}", f"localhost:{port}"):
            raise RequestError(403, "仅允许本机访问。")
        origin = self.headers.get("Origin")
        if origin is not None and origin != f"http://{host}":
            raise RequestError(403, "请求来源不匹配。")
        if self.headers.get("Sec-Fetch-Site") == "cross-site" and self.path.startswith("/api/"):
            raise RequestError(403, "不接受跨站请求。")

    def _body(self, token_header, *, limit=BODY_LIMIT):
        if self.headers.get(token_header) != self.token:
            raise RequestError(403, "本机会话已失效，请刷新页面。")
        if self.headers.get_content_type() != "application/json":
            raise RequestError(415, "请求必须为 JSON。")
        length = self.headers.get("Content-Length", "")
        if not length.isdecimal() or len(length) > 10 or not 0 < int(length) <= limit:
            raise RequestError(413, "请求大小无效。")
        try:
            payload = json.loads(self.rfile.read(int(length)).decode("utf-8"))
        except (UnicodeError, ValueError) as error:
            raise RequestError(400, "无效的 JSON。") from error
        return payload

    def do_GET(self):
        try:
            self._check_origin()
            path = urlsplit(self.path).path
            if self.shared is None or self.shared.authorize(self, path):
                self._handle(path)
        except CompileError as error:
            self._json(422, {"error": str(error), "diagnostics": [error.diagnostic]})
        except ModelError as error:
            self._json(422, {"error": str(error), "code": "model_configuration"})
        except PluginError as error:
            self._json(422, {"error": str(error), "code": "plugin_unavailable"})
        except RequestError as error:
            self._json(error.status, {"error": str(error)})
        except ExecutionError as error:
            status = {"not_found": 404, "stale_binding": 409, "wait_closed": 409, "idempotency_conflict": 409,
                      "stale_compilation": 409, "trial_not_ready": 409, "model_outcome_unknown": 409,
                      "source_unavailable": 409, "wrong_actor": 403, "workspace_quota_exceeded": 429,
                      "workspace_quota_required": 503}.get(error.code, 422)
            payload = {"error": str(error), "code": error.code}
            if error.failed_call_id is not None:
                payload["failed_call_id"] = error.failed_call_id
            self._json(status, payload)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception:
            self.log_error("canvas request failed")
            self._json(500, {"error": "画布服务处理失败，请检查数据库连接和服务日志。"})

    do_POST = do_GET


class CanvasHandler(LocalHandler):
    surface = "author"

    def _handle(self, path):
        if self.command == "GET":
            if path == "/api/session":
                self._json(200, {"token": self.token, "surface": self.surface})
                return
            if path == "/":
                page = assets(self.server).joinpath("index.html").read_text(encoding="utf-8")
                self._send(200, page.replace("__CANVAS_TOKEN__", self.token).encode(), "text/html; charset=utf-8")
                return
            if APP_PAGE.fullmatch(path) and self.server.app_origin:
                self._send(303, b"", "text/plain", headers=[("Location", self.server.app_origin + self.path)])
                return
            if path.startswith("/assets/") and path[8:] in ASSETS:
                name = path[8:]
                self._send(200, assets(self.server).joinpath(name).read_bytes(), ASSETS[name])
                return
            api = self.api.for_member(*self.member) if self.member else self.api
            self._json(200, api.dispatch("GET", self.path))
            return
        # JSON escapes can expand one document byte to six. Check the decoded document separately.
        limit = RUN_BODY_LIMIT if path.endswith(("/runs", "/plugins/bind")) else BODY_LIMIT
        if path == "/api/applications/import":
            limit = 6 * FLOWFILE_LIMIT + 4096
        api = self.api.for_member(*self.member) if self.member else self.api
        self._json(200, api.dispatch("POST", path, self._body("X-Canvas-Token", limit=limit)))


# Only this listener serves reader credentials, the published UI and its commands.
# A random durable browser capability identifies a reader; the database stores its digest.
class PublishedHandler(LocalHandler):
    surface = "app"
    public_assets = {name: ASSETS[name] for name in ("logo.svg", "logo-dark.svg", "icon.svg")}
    public_assets.update({"release.js": ASSETS["app.js"], "release.css": ASSETS["app.css"]})

    @staticmethod
    def _reader_cookie():
        return f"orchpact_reader={secrets.token_urlsafe(32)}; Path=/; HttpOnly; SameSite=Lax; Max-Age=31536000"

    def _reader(self):
        cookies = SimpleCookie()
        try:
            cookies.load(self.headers.get("Cookie", ""))
        except CookieError:
            return None
        cookie = cookies.get("orchpact_reader")
        if cookie and re.fullmatch(r"[A-Za-z0-9_-]{43}", cookie.value):
            return cookie.value
        return None

    def _handle(self, path):
        reader = self._reader()
        if self.command == "GET" and path == "/api/session":
            headers = []
            if not reader and self.shared is None:
                headers.append(("Set-Cookie", self._reader_cookie()))
            data = json.dumps({"surface": self.surface, "token": self.token}).encode()
            self._send(200, data, "application/json; charset=utf-8", headers=headers)
            return
        if self.command == "GET":
            page = APP_PAGE.fullmatch(path)
            if page:
                release = self.api.release(page["app"], int(page["version"]))
                kind = self.api.view_kind(release)
                title = page["app"]
                if isinstance(release, dict):
                    title = release["program"]["application"].get("title", title)
                headers = []
                if not reader and self.shared is None:
                    headers.append(("Set-Cookie", self._reader_cookie()))
                html = assets(self.server).joinpath("release.html").read_text(encoding="utf-8")
                html = html.replace("__APP_TOKEN__", self.token).replace("__APP_VIEW__", "workflow" if kind == "workflow" else "custom")
                self._send(200, html.replace("__APP_TITLE__", escape(title)).encode(), "text/html; charset=utf-8", headers=headers)
                return
            if path.startswith("/assets/") and path[8:] in self.public_assets:
                name = path[8:]
                self._send(200, assets(self.server).joinpath(name).read_bytes(), self.public_assets[name])
                return
        if not path.startswith("/api/apps/"):
            raise RequestError(404, "未找到此资源。")
        if not reader and self.member is None:
            raise RequestError(403, "请先打开应用链接以建立审阅会话。")
        limit = RUN_BODY_LIMIT if path.endswith("/runs") else BODY_LIMIT
        payload = self._body("X-App-Token", limit=limit) if self.command == "POST" else None
        identity = ({"actor_id": self.member[0], "trusted_member": True} if self.member else
                    {"actor_id": "reader:" + sha256(reader.encode("ascii")).hexdigest(), "session_reader": True})
        self._json(200, self.api.dispatch(self.command, path, payload, **identity))


def _handler(handler, api, access, origin):
    if (access is None) != (origin is None):
        raise ValueError("共享服务需要成员权限配置和 HTTPS 来源。")
    shared = None
    if access is not None:
        workspace = api.identity["workspace_id"] if handler is CanvasHandler else api.workspace_id
        if workspace != access.workspace:
            raise ValueError("共享服务的成员权限和应用必须属于同一个工作空间。")
        shared = SharedAccess(access, origin, handler.surface)
    return partial(handler, api=api, token=secrets.token_urlsafe(32), shared=shared)


def create_server(api, port=8765, *, app_origin=None, access=None, origin=None):
    handler = _handler(CanvasHandler, api, access, origin)
    server = ThreadingHTTPServer(("127.0.0.1", port), handler)
    server.app_origin = app_origin
    return server


def create_app_server(api, port=0, *, access=None, origin=None):
    handler = _handler(PublishedHandler, api, access, origin)
    return ThreadingHTTPServer(("127.0.0.1", port), handler)
