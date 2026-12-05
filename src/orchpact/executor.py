"""Transactional command API for compiled programs, workspace models and local plugins."""

from copy import deepcopy
from functools import partial
from uuid import UUID, uuid4

from psycopg.types.json import Jsonb

from .bindings import ExternalTextBinding, OfflineBinding
from .compiler import canonical_json, compile_workflow
from .machine import ExecutionError, drive, initialize, resume, selected_partition
from .model_calls import ModelCommand, digest, require_request_key
from .review import ReviewError, validate_action
from .schema import CompileError, TEXT_MODEL_INTERFACE, model_resource, require_plugin_models
from .trial_sources import trial_document
from .trial_traces import node_calls, record_offline
from .workspace_models import WorkspaceModels, WorkspaceTextModel
from .workspace_plugins import WorkspacePlugins


def _identifier(value, name):
    if not isinstance(value, str) or not value.strip() or len(value.encode("utf-8")) > 512 or "\0" in value:
        raise ExecutionError(f"Invalid {name}.", code="invalid_identifier")
    return value


def _run_id(value):
    try:
        return str(UUID(value))
    except (AttributeError, ValueError, TypeError) as error:
        raise ExecutionError("Unknown run.", code="not_found") from error


_TRIAL_SCOPE = """workspace_id=%s AND owner_id=%s AND release_id IS NULL
                  AND program->'application'->>'id'=%s"""


def _trial_scope(workspace_id, actor_id, app_id):
    return (_identifier(workspace_id, "workspace"), _identifier(actor_id, "actor"), app_id)


def _trial_row(conn, scope, run_id, projection):
    # Projections are fixed SELECT expressions at the call sites; all identity values are parameters.
    row = conn.execute(f"SELECT {projection} FROM orchpact_runs WHERE {_TRIAL_SCOPE} AND run_id=%s",
                       (*scope, run_id)).fetchone()
    if row is None:
        raise ExecutionError("Unknown run.", code="not_found")
    return row


def _binding_spec(binding, workspace_id, *, legacy=False):
    if isinstance(binding, ExternalTextBinding):
        return {"interface": binding.interface, "implementation_id": binding.implementation_id,
                "dispatch": "external", "connection": binding.connection.implementation_id}
    if isinstance(binding, WorkspaceTextModel):
        details = ({"billing": "workspace_provider_account", "payer_workspace": workspace_id,
                    "credits_per_call": 1} if legacy else {"dispatch": "external"})
        return {"interface": binding.interface, "implementation_id": binding.implementation_id, **details}
    if not isinstance(binding, OfflineBinding):
        raise ExecutionError("This executor requires a registered offline binding.", code="binding_unavailable")
    _identifier(binding.implementation_id, "binding implementation ID")
    return {"interface": binding.interface, "implementation_id": binding.implementation_id,
            **({"credits_per_call": 0} if legacy else {})}


def _external(pin):
    return pin.get("dispatch") == "external" or pin.get("billing") == "workspace_provider_account"


def _response(run_id, state):
    view = {"run_id": run_id, "status": state["status"]}
    if state["status"] == "waiting":
        view.update(state["wait"])
    else:
        result = state["result"]
        if isinstance(result, dict) and str(result.get("$type", "")).startswith("Accepted<"):
            view.update(candidate=result["candidate"], binding=result["binding"],
                        acceptance={k: result[k] for k in ("event_id", "actor_id", "policy")})
        else:
            view["result"] = result
    return view


def _owner_view(view):
    interaction = view.get("interaction")
    if interaction is None:
        return view
    if interaction["actor"] == "reviewer":
        return {"run_id": view["run_id"], "status": "waiting", "interaction": interaction, "can_act": False}
    return {**view, "can_act": True}


class Executor:
    """Resolve workspace implementations and pin each run to its original payer and bindings."""

    # Historical integration fixtures override this to construct pre-plugin runs.
    allow_new_legacy_models = False

    def __init__(self, store, bindings, *, plugins=None, models=None):
        self.store = store
        self.bindings = dict(bindings)
        if any(binding.interface != "core.text" for binding in self.bindings.values()):
            raise ExecutionError("插件须通过工作空间绑定。", code="binding_unavailable")
        self.plugins = plugins if plugins is not None else WorkspacePlugins(store)
        self.models = models if models is not None else WorkspaceModels(store)

    def validate_new_definition(self, source):
        if not self.allow_new_legacy_models:
            require_plugin_models(source)

    def _available(self, conn, workspace_id, program, aliases, *, snapshot=None, resume_run=False):
        available = {}
        resolved = {}
        for alias in aliases:
            if program["resources"][alias]["kind"] != "core.text":
                continue
            pin = snapshot[alias] if snapshot is not None else None
            if not self.allow_new_legacy_models and not (resume_run and pin):
                continue
            if pin is None or _external(pin):
                key = pin["implementation_id"] if pin else None
                if key not in resolved:
                    resolved[key] = self.models.resolve(conn, workspace_id, key)
                if resolved[key] is not None:
                    available[alias] = resolved[key]
                    continue
                if pin:
                    continue
            if alias in self.bindings:
                available[alias] = self.bindings[alias]
        plugins = self.plugins.resolved(conn, workspace_id, program, aliases, pins=snapshot)
        for name, plugin in plugins.items():
            binding = plugin.binding
            if binding.interface == TEXT_MODEL_INTERFACE:
                connection_id = (plugin.configuration or {}).get("connection")
                if not connection_id:
                    continue
                connection = self.models.resolve(conn, workspace_id, connection_id)
                if connection is None:
                    continue
                binding = ExternalTextBinding(binding.interface, binding.implementation_id, connection, binding.handler)
            available[name] = binding
        return available

    def authoring_model(self, definition, workspace_id):
        models = [name for name, spec in definition.get("resources", {}).items()
                  if spec.get("interface") == TEXT_MODEL_INTERFACE]
        if not models:
            if self.allow_new_legacy_models and any(spec.get("kind") == "core.text" for spec in definition.get("resources", {}).values()):
                return self.models.author(workspace_id) if self.models else None
            # An empty canvas may still have an explicitly granted authoring provider.
            models = ["writer"]
            definition = {"types": {}, "resources": {"writer": {"kind": "plugin", "interface": TEXT_MODEL_INTERFACE,
                                                   "effects": ["plugin.model"], "usage": "request"}}}
        if len(models) > 1 and "writer" not in models:
            return None
        name = "writer" if "writer" in models else models[0]
        with self.store.transaction() as conn:
            return self._available(conn, workspace_id, definition, [name]).get(name)

    def publication_bindings(self, conn, workspace_id, program):
        parts = program["partitions"][program["application"]["entry"]]
        aliases = sorted({name for part in parts for name in part["required_resources"]})
        available = self._available(conn, workspace_id, program, aliases)
        return self._snapshot(program, available.keys(), available, workspace_id)

    def available_resources(self, program, *, workspace_id, release=None):
        """Advertise only implementations available to this specific release."""
        parts = program["partitions"][program["application"]["entry"]]
        aliases = sorted({name for part in parts for name in part["required_resources"]})
        with self.store.transaction() as conn:
            pins = None
            if release is not None:
                row = self.store.get_release(conn, workspace_id, *release)
                if row is None:
                    return set()
                pins = row["binding_snapshot"] or {}
            if pins is None:
                return set(self._available(conn, workspace_id, program, aliases))
            available = self._available(conn, workspace_id, program, pins, snapshot=pins)
            return {alias for alias, binding in available.items()
                    if _binding_spec(binding, workspace_id, legacy="credits_per_call" in pins[alias]) == pins[alias]}

    def _snapshot(self, program, aliases, available, workspace_id):
        snapshot = {}
        for alias in aliases:
            binding = available.get(alias)
            spec = program["resources"][alias]
            interface = "core.text" if spec["kind"] == "core.text" else spec["interface"]
            if binding is None and spec["kind"] == "core.text":
                raise ExecutionError(f"请先在工作空间配置文本模型，以运行模型节点 {alias}。", code="binding_unavailable")
            if binding is None:
                raise ExecutionError(f"工作空间 {workspace_id} 缺少可用绑定 {alias}（{interface}）。请先安装并绑定兼容的实现。", code="binding_unavailable")
            installed = _binding_spec(binding, workspace_id, legacy="budget" in program)
            if installed["interface"] != interface:
                raise ExecutionError(f"No compatible offline binding for {alias} ({interface}).",
                                     code="binding_unavailable")
            snapshot[alias] = installed
        return snapshot

    def _advance(self, conn, run_id, program, state, snapshot, available, workspace_id, *, trial, command=None):
        # Confirmation delivers the stored preview even if a renderer has been removed.
        bound = {alias: available[alias] for alias, original in snapshot.items()
                 if alias in available and _binding_spec(available[alias], workspace_id,
                                                          legacy="credits_per_call" in original) == original}
        call = command.record if command is not None else None
        trace_offline = partial(record_offline, conn, run_id) if trial else None
        for accepted in drive(program, state, bound, run_id, invoke_model=call, trace_offline=trace_offline):
            self.store.record_acceptance(conn, run_id, accepted)
        if state["status"] == "waiting":
            self.store.open_wait(conn, run_id, state["wait"])
        self.store.save_state(conn, run_id, state)
        return _response(run_id, state)

    def start(self, program, inputs, *, workspace_id, actor_id, request_key=None):
        """Start trusted IR; reuse a request key to recover the exact initial response."""
        return self._start(deepcopy(program), inputs, workspace_id, actor_id, request_key, release=None)

    def start_trial(self, source, inputs, *, program_sha256, workspace_id, actor_id, request_key=None):
        """Create the author's instance from the reviewed program and its exact editable source."""
        source = deepcopy(source)
        program = compile_workflow(source)
        if program["program_sha256"] != program_sha256:
            raise ExecutionError("当前定义已变更，请重新编译后试运行。", code="stale_compilation")
        return self._start(program, inputs, workspace_id, actor_id, request_key, release=None, source=source)

    def start_published(self, app_id, version, inputs, *, workspace_id, actor_id, request_key=None):
        return self._start(None, inputs, workspace_id, actor_id, request_key, release=(app_id, version))

    def _start(self, program, inputs, workspace_id, actor_id, request_key, *, release, source=None):
        _identifier(workspace_id, "workspace")
        _identifier(actor_id, "actor")
        with self.store.transaction() as conn:
            release_id = None
            release_pins = None
            if release is not None:
                row = self.store.get_release(conn, workspace_id, *release)
                if row is None:
                    raise ExecutionError("未找到该应用版本。", code="not_found")
                program, release_id, release_pins = row["program"], row["release_id"], row["binding_snapshot"] or {}
            state = initialize(program, inputs)
            fingerprint = digest([release, program["program_sha256"], state["inputs"]])
            previous = None
            if request_key is not None:
                require_request_key(request_key)
                identity = (workspace_id, actor_id, request_key)
                conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (canonical_json(identity),))
                previous = conn.execute("""
                    SELECT c.run_id::text, c.fingerprint, c.response, r.trial_source->'presentation' AS presentation
                    FROM orchpact_start_commands c JOIN orchpact_runs r USING (run_id)
                    WHERE c.workspace_id=%s AND c.owner_id=%s AND c.request_key=%s
                """, identity).fetchone()
            if previous:
                if previous["fingerprint"] != fingerprint:
                    raise ExecutionError("此启动请求键已用于其他输入或版本。", code="idempotency_conflict")
                if source is not None and previous["presentation"] != source.get("presentation"):
                    raise ExecutionError("此试运行请求键已用于另一版页面呈现。", code="idempotency_conflict")
                if previous["response"] is not None:
                    return previous["response"]
                run_id = previous["run_id"]
            else:
                try:
                    self.validate_new_definition(program)
                except CompileError as error:
                    raise ExecutionError(str(error), code="binding_unavailable") from error
                aliases = selected_partition(program, program["application"]["entry"], state["inputs"])["required_resources"]
                if release_pins is not None:
                    missing = sorted(set(aliases) - release_pins.keys())
                    if missing:
                        raise ExecutionError("此发布版本未固定所需绑定：" + "、".join(missing)
                                             + "。请使用相应绑定重新试运行并发布新版本。", code="binding_unavailable")
                available = self._available(conn, workspace_id, program, aliases, snapshot=release_pins)
                snapshot = self._snapshot(program, aliases, available, workspace_id)
                if release_pins is not None and any(pin != release_pins[name] for name, pin in snapshot.items()):
                    raise ExecutionError("此版本的插件绑定已变更或撤权。", code="binding_unavailable")
                remote = any(_external(pin) for pin in snapshot.values())
                if remote:
                    require_request_key(request_key)
                run_id = str(uuid4())
                self.store.create_run(conn, run_id, workspace_id, actor_id, program, snapshot, state,
                                      release_id=release_id, source=source)
                if request_key is not None:
                    conn.execute("""
                        INSERT INTO orchpact_start_commands (workspace_id, owner_id, request_key, fingerprint, run_id)
                        VALUES (%s,%s,%s,%s,%s)
                    """, (*identity, fingerprint, run_id))
                if not remote:
                    view = _owner_view(self._advance(conn, run_id, program, state, snapshot, available,
                                                     workspace_id, trial=release is None))
                    if request_key is not None:
                        conn.execute("UPDATE orchpact_start_commands SET response=%s WHERE run_id=%s", (Jsonb(view), run_id))
                    return view

        # The run, payer, provider revision and start key must survive any dispatch or transaction failure.
        with self.store.transaction() as conn:
            run = self._load_run(conn, workspace_id, run_id, actor_id, lock=True, release=release, owner_only=True)
            cached = conn.execute("SELECT response FROM orchpact_start_commands WHERE run_id=%s", (run_id,)).fetchone()
            if cached["response"] is not None:
                return cached["response"]
            program, snapshot = run["program"], run["bindings"]
            available = self._available(conn, workspace_id, program, snapshot, snapshot=snapshot, resume_run=True)
            command = ModelCommand(self.store, workspace_id, actor_id, run_id + ":start", fingerprint,
                                   run_id, program.get("budget", {}).get("max_credits"), trace_trial=release is None)
            view = _owner_view(self._advance(conn, run_id, program, run["state"], snapshot, available,
                                             workspace_id, trial=release is None, command=command))
            conn.execute("UPDATE orchpact_start_commands SET response=%s WHERE run_id=%s", (Jsonb(view), run_id))
            return view

    def _load_run(self, conn, workspace_id, run_id, actor_id, *, lock, release, owner_only=False):
        _identifier(actor_id, "actor")
        # Only published runs can be opened by someone other than their author.
        run = self.store.get_run(conn, _identifier(workspace_id, "workspace"), run_id,
                                 owner_id=actor_id if owner_only or release is None else None, lock=lock, release=release)
        if run is None:
            raise ExecutionError("Unknown run.", code="not_found")
        return run

    def _reviewer_role(self, conn, run, actor_id, interaction):
        if interaction and interaction["actor"] == "reviewer" and actor_id != run["owner_id"]:
            role = interaction["role"]
            if self.store.has_role(conn, run["workspace_id"], actor_id, role):
                return role
        raise ExecutionError("Unknown run.", code="not_found")

    def inbox(self, *, workspace_id, actor_id, release):
        """List the caller's currently actionable published waits without disclosing inputs."""
        with self.store.transaction() as conn:
            return self.store.reviewer_inbox(conn, _identifier(workspace_id, "workspace"),
                                             _identifier(actor_id, "actor"), *release)

    def get(self, run_id, *, workspace_id, actor_id, release=None):
        """Read the stored preview or delivery, including after a process restart."""
        run_id = _run_id(run_id)
        with self.store.transaction() as conn:
            run = self._load_run(conn, workspace_id, run_id, actor_id, lock="share", release=release)
            view = _response(run_id, run["state"])
            if run["owner_id"] == actor_id:
                return _owner_view(view)
            self._reviewer_role(conn, run, actor_id, view.get("interaction"))
            # Only the selected preview is assigned to this role. Source values may
            # carry private inputs used to produce it, including unrelated documents.
            candidate = {**view["candidate"], "source": {"revision_id": view["binding"]["source_revision"]}}
            return {**view, "candidate": candidate, "can_act": True}

    def trial_history(self, *, workspace_id, actor_id, app_id, cursor=None, limit=25):
        scope = _trial_scope(workspace_id, actor_id, app_id)
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ExecutionError("每页可读取 1 至 100 条试运行记录。", code="invalid_limit")
        with self.store.transaction() as conn:
            after, params = "", ()
            if cursor is not None:
                cursor = _run_id(cursor)
                stamp = _trial_row(conn, scope, cursor, "started_at")["started_at"]
                if stamp is None:
                    after, params = " AND started_at IS NULL AND run_id < %s", (cursor,)
                else:
                    after = " AND ((started_at, run_id) < (%s, %s) OR started_at IS NULL)"
                    params = (stamp, cursor)
            rows = conn.execute(f"""
                SELECT run_id::text, program->>'program_sha256' AS program_sha256,
                       state->>'status' AS status, started_at
                FROM orchpact_runs WHERE {_TRIAL_SCOPE}{after}
                ORDER BY started_at DESC NULLS LAST, orchpact_runs.run_id DESC LIMIT %s
            """, (*scope, *params, limit + 1)).fetchall()
        page = rows[:limit]
        for row in page:
            if row["started_at"] is not None:
                row["started_at"] = row["started_at"].isoformat()
        return {"runs": page, "next_cursor": page[-1]["run_id"] if len(rows) > limit else None}

    def trial_inputs(self, run_id, *, workspace_id, actor_id, app_id):
        run_id = _run_id(run_id)
        with self.store.transaction() as conn:
            row = _trial_row(conn, _trial_scope(workspace_id, actor_id, app_id), run_id, "inputs")
            return {"run_id": run_id, "inputs": row["inputs"]}

    def trial_actions(self, run_id, *, workspace_id, actor_id, app_id):
        with self.store.transaction() as conn:
            return _trial_row(conn, _trial_scope(workspace_id, actor_id, app_id), _run_id(run_id),
                              "program->'review'->'actions' AS actions")["actions"] or {}

    def trial_source(self, run_id, *, workspace_id, actor_id, app_id):
        with self.store.transaction() as conn:
            row = _trial_row(conn, _trial_scope(workspace_id, actor_id, app_id), _run_id(run_id),
                             "trial_source, program")
        return trial_document(row["trial_source"], row["program"])

    def trial_nodes(self, run_id, *, workspace_id, actor_id, app_id):
        run_id = _run_id(run_id)
        with self.store.transaction() as conn:
            row = _trial_row(conn, _trial_scope(workspace_id, actor_id, app_id), run_id,
                             "program->'instructions' AS instructions, program->'resources' AS resources")
        nodes = [{"workflow": ins["workflow"], "node": ins["node"]} for ins in row["instructions"]
                 if ins["op"] == "CALL" and "callee_pc" not in ins
                 and model_resource(row["resources"][ins["operand"]["target"]])]
        return {"run_id": run_id, "nodes": nodes}

    def trial_trace(self, run_id, *, workspace_id, actor_id, app_id, workflow, node):
        """Read one node's observed calls without resolving resources or advancing the run."""
        run_id = _run_id(run_id)
        with self.store.transaction() as conn:
            run = _trial_row(conn, _trial_scope(workspace_id, actor_id, app_id), run_id,
                             "program->>'program_sha256' AS program_sha256")
            return {"run_id": run_id, "program_sha256": run["program_sha256"], "workflow": workflow, "node": node,
                    "calls": node_calls(conn, run_id, workflow, node)}

    def submit(self, run_id, action, *, workspace_id, actor_id, channel, request_key, release=None, retry_failed=None):
        """Consume a UI action. actor_id, workspace_id and channel come from the trusted host."""
        run_id = _run_id(run_id)
        _identifier(request_key, "request key")
        _identifier(channel, "channel")
        action = deepcopy(action)
        try:
            fingerprint = digest([channel, action] if retry_failed is None else [channel, action, retry_failed])
        except (ValueError, TypeError) as error:
            raise ExecutionError("Invalid JSON action.", code="invalid_action") from error

        with self.store.transaction() as conn:
            run = self._load_run(conn, workspace_id, run_id, actor_id, lock=True, release=release)
            owner = run["owner_id"] == actor_id
            receipt = self.store.get_receipt(conn, run_id, actor_id, request_key)
            if receipt is not None:
                if not owner:
                    self._reviewer_role(conn, run, actor_id, receipt["interaction"])
                if fingerprint != receipt["fingerprint"]:
                    raise ExecutionError("Request key already used with another action.", code="idempotency_conflict")
                return receipt["response"]

            state, program = run["state"], run["program"]
            wait = self.store.get_open_wait(conn, run_id)
            role = None if owner else self._reviewer_role(conn, run, actor_id, (wait or {}).get("interaction"))
            if wait is None or state["status"] != "waiting":
                raise ExecutionError("This run has no open review.", code="wait_closed")
            if wait != state["wait"]:
                raise ExecutionError("Stored wait and instruction checkpoint disagree.", code="invalid_checkpoint")
            try:
                validated = validate_action(program[wait["form"]],
                                            {**wait["binding"], "owner_id": run["owner_id"], "status": "open",
                                             "interaction": wait.get("interaction")},
                                            action, actor_id=actor_id, channel=channel, granted_role=role)
            except ReviewError as error:
                raise ExecutionError(str(error), code=error.code) from error
            if "task" in wait:
                task = wait["task"]
                alias = task["channel"]
                channels = self.plugins.resolved(conn, workspace_id, program, [alias], pins=run["bindings"])
                provider = channels.get(alias)
                if provider is None or provider.binding.implementation_id != run["bindings"][alias]["implementation_id"]:
                    raise ExecutionError(f"{alias}: 原待办渠道未安装或已撤权。", code="binding_unavailable")
                reply = provider.binding.receive_task(reference=task["reference"], action=deepcopy(action))
                if reply != action:
                    raise ExecutionError("待办渠道的回执与用户提交的决定不一致。", code="invalid_task_reply")
            # A reviewer can authorize a transition, but only the run's original payer
            # may be charged. Bind recoverable provider effects to the deciding actor too.
            command = ModelCommand(self.store, workspace_id, run["owner_id"], run_id + ":" + wait["binding"]["wait_id"],
                                   digest([channel, action] if owner else [actor_id, channel, action]), run_id,
                                   program.get("budget", {}).get("max_credits"), trace_trial=release is None)
            try:
                remote = any(_external(pin) for pin in run["bindings"].values())
                if remote:
                    command = command.wait_action(conn, actor_id=actor_id, request_key=request_key,
                                                  retry_failed=retry_failed)
                elif retry_failed is not None:
                    raise ExecutionError("该操作没有可重试的模型调用。", code="retry_not_available")
                resume(program, state, validated)
                event_id = state["event"]["event_id"]
                self.store.close_wait(conn, run_id, wait["binding"], validated, event_id=event_id)
                available = self._available(conn, workspace_id, program, run["bindings"], snapshot=run["bindings"],
                                            resume_run=True)
                view = self._advance(conn, run_id, program, state, run["bindings"], available, workspace_id,
                                     trial=release is None, command=command)
            except ValueError as error:
                if owner:
                    raise
                # Provider and plugin diagnostics from subsequent nodes may quote private inputs.
                raise ExecutionError("本次审核尚未完成，请联系工作空间管理员核对后续节点。",
                                     code=getattr(error, "code", "execution_error"),
                                     failed_call_id=getattr(error, "failed_call_id", None)) from error
            if owner:
                view = _owner_view(view)
            else:
                # Replaying the receipt must never expose the following owner's wait or final file.
                view = {"run_id": run_id, "status": "submitted", "event_id": event_id, "action": validated.kind}
            self.store.put_receipt(conn, run_id, actor_id, request_key, fingerprint, view, event_id=event_id)
            return view
