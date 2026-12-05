"""User-facing commands on immutable application versions. The host supplies identity and form presentation."""

import re

from .compiler import check_input_records
from .releases import Releases
from .schema import NAME


VERSION_PATH = rf"/apps/(?P<app>{NAME})/v/(?P<version>[1-9][0-9]{{0,9}})"
APP_PAGE = re.compile(VERSION_PATH + "/?")
RUN_ROUTE = r"/runs/(?P<run>[0-9a-fA-F-]{36})(?P<command>/actions|/confirm)?"
APP_API = re.compile(r"/api" + VERSION_PATH + rf"(?P<tail>/me|/inbox|/runs|{RUN_ROUTE})?")


class RequestError(ValueError):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def fields(value, expected, optional=()):
    if (not isinstance(value, dict) or not set(expected) <= value.keys()
            or not value.keys() <= set(expected) | set(optional)):
        raise RequestError(400, "请求字段不匹配。")
    return value


def review_command(payload, command, actions=None):
    fields(payload, ("kind", "binding", "fields", "request_key"), ("retry_failed",))
    confirm = command == "/confirm"
    channel = "explicit_confirmation" if confirm else "form"
    if actions is None:
        if (payload["kind"] == "confirm") != confirm:
            raise RequestError(400, "确认交付须使用单独的确认操作。")
    elif not isinstance(payload["kind"], str) or channel not in actions.get(payload["kind"], {}).get("via", []):
        raise RequestError(400, "此操作未在当前工作流的交互渠道中声明。")
    action = {key: payload[key] for key in ("kind", "binding", "fields")}
    options = {"channel": channel, "request_key": payload["request_key"]}
    if "retry_failed" in payload:
        value = payload["retry_failed"]
        if not isinstance(value, str) or len(value) != 36:
            raise RequestError(400, "重试须指定已失败的模型调用编号。")
        options["retry_failed"] = value
    return action, options


def view_result(executor, identity, response):
    if response.get("candidate"):
        return {**response, **executor.plugins.presentation(**identity, view=response)}
    return response


def uses_interactions(program):
    return any(row["op"] == "AWAIT" and "interaction" in row["operand"] for row in program["instructions"])


def workflow_form(program):
    application = program["application"]
    inputs = program["workflows"][application["entry"]]["inputs"]
    # Older stored snapshots also need bounded rendering even though they remain immutable.
    check_input_records(inputs, program["types"], application["entry"])
    types = {}
    pending = [kind for kind in inputs.values() if isinstance(kind, str)]
    while pending:
        name = pending.pop()
        if name in types or name not in program["types"]:
            continue
        spec = types[name] = program["types"][name]
        pending.extend(spec.get("record", {}).values())
        if "list" in spec:
            pending.append(spec["list"])
    form = {"kind": "workflow", "title": application.get("title", application["id"]),
            "inputs": inputs, "types": types,
            "input_labels": application.get("input_labels", {}),
            "actions": program.get("review", {}).get("actions", {})}
    if uses_interactions(program):
        form["uses_interactions"] = True
    return form


def offered_actions(response, actions):
    if response.get("can_act") is False:
        return {}
    assignment = response.get("interaction")
    return actions if not assignment else {key: actions[key] for key in assignment["actions"]}


class PublishedAppAPI:
    def __init__(self, releases, executor, *, workspace_id, app_id, form, generic_executor=None, form_supports=None):
        self.releases, self.executor = releases, executor
        self.workspace_id, self.app_id, self.form = workspace_id, app_id, form
        self.form_supports = form_supports
        self.generic_executor = generic_executor or executor
        self.generic_releases = releases if self.generic_executor is executor else Releases(self.generic_executor)

    def view_kind(self, release):
        program = release["program"]
        if (release["app_id"] == self.app_id and self.form is not None and not uses_interactions(program)
                and (self.form_supports is None or self.form_supports(program))):
            return "custom"
        return "workflow"

    def _require_app(self, app):
        if app != self.app_id and not self.executor.store.registered_application(self.workspace_id, app):
            raise RequestError(404, "未找到此应用。")

    def release(self, app, version):
        self._require_app(app)
        return self.releases.get(app, version, workspace_id=self.workspace_id)

    def dispatch(self, method, path, payload=None, *, actor_id, session_reader=False, trusted_member=False):
        match = APP_API.fullmatch(path)
        if not match:
            raise RequestError(404, "未找到此资源。")
        app, version = match["app"], int(match["version"])
        executor = self.executor if app == self.app_id else self.generic_executor
        releases = self.releases if app == self.app_id else self.generic_releases
        self._require_app(app)
        # Generic controls and labels always come from the selected version, including during review.
        release = releases.get(app, version, workspace_id=self.workspace_id)
        custom = self.view_kind(release) == "custom"
        if method == "GET" and not match["tail"]:
            program = release["program"]
            available = executor.available_resources(program, workspace_id=self.workspace_id, release=(app, version))
            form = workflow_form(program)
            if custom:
                form.update(self.form(program, available))
            meta = {key: release[key] for key in ("app_id", "version", "program_sha256")}
            partitions = program["partitions"][program["application"]["entry"]]
            return {**meta, **form, "presentation": release.get("presentation") or {"version": 1},
                    "requirements": [{"inputs": item["inputs"],
                                      "missing": sorted(set(item["required_resources"]) - available)}
                                     for item in partitions]}
        reader_info = {"actor_id": actor_id}
        if trusted_member:
            reader_info.update(identity_required=True, linked=True)
        elif session_reader:
            # A browser capability alone cannot distinguish two people across devices.
            # Require an operator-verified account for every participant on a reviewed release.
            required = any(row["op"] == "AWAIT" and row["operand"].get("interaction", {}).get("actor") == "reviewer"
                           for row in release["program"]["instructions"])
            account = executor.store.resolve_identity(self.workspace_id, actor_id) if required else None
            reader_info.update(reader_id=actor_id, identity_required=required, linked=account is not None)
            if required and account is None and not (method == "GET" and match["tail"] in ("/me", "/inbox")):
                raise RequestError(403, "请管理员将当前浏览器登记到你的工作空间账号，再操作这项应用。")
            if account is not None:
                reader_info["actor_id"] = account
        identity = {"workspace_id": self.workspace_id, "actor_id": reader_info["actor_id"]}
        if method == "GET" and match["tail"] == "/me":
            return reader_info
        if method == "GET" and match["tail"] == "/inbox":
            if reader_info.get("identity_required") and not reader_info["linked"]:
                return {"items": []}
            return {"items": executor.inbox(**identity, release=(app, version))}
        if method == "POST" and match["tail"] == "/runs":
            fields(payload, ("inputs",), ("request_key",))
            response = releases.start(app, version, payload["inputs"], **identity, request_key=payload.get("request_key"))
        elif method == "GET" and match["run"] and not match["command"]:
            response = releases.get_run(app, version, match["run"], **identity)
        elif method == "POST" and match["command"]:
            actions = None if custom else release["program"].get("review", {}).get("actions", {})
            action, options = review_command(payload, match["command"], actions)
            response = releases.submit(app, version, match["run"], action, **options, **identity)
        else:
            raise RequestError(404, "未找到此操作。")
        if not custom and response.get("status") == "waiting":
            response = {**response, "actions": offered_actions(response, release["program"]["review"]["actions"])}
        return view_result(executor, identity, response)
