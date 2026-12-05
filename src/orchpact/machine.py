"""Interpret a published V1 instruction table. All resumable state is JSON data."""

from base64 import b64decode
from binascii import Error as Base64Error
from copy import deepcopy
from hashlib import sha256
import re
from uuid import uuid4

from .bindings import OfflineBinding
from .compiler import canonical_json
from .review import ValidatedAction
from .schema import MODEL_IMAGE_MEDIA, model_resource


MAX_FILE_BYTES = 8 * 1024 * 1024
MAX_FILES = 32
MAX_FILES_BYTES = 20 * 1024 * 1024


class ExecutionError(ValueError):
    """The published program, invocation, or resource result violates its contract."""

    def __init__(self, message, *, code="execution_error", failed_call_id=None):
        super().__init__(message)
        self.code = code
        self.failed_call_id = failed_call_id


def _require(test, message):
    if not test:
        raise ExecutionError(message)


def _check_program(program):
    _require(isinstance(program, dict) and program.get("format") == "orchpact.ir.v1",
             "expected a compiled orchpact.ir.v1 program")
    body = {k: v for k, v in program.items() if k != "program_sha256"}
    digest = sha256(canonical_json(body).encode("utf-8")).hexdigest()
    _require(digest == program.get("program_sha256"), "program SHA-256 mismatch")


def selected_partition(program, workflow, inputs):
    for part in program["partitions"][workflow]:
        if all(inputs.get(k) == v for k, v in part["inputs"].items()):
            return part
    raise ExecutionError(f"{workflow}: no partition for these frozen inputs")


def _file_bytes(value, media):
    _require(isinstance(value, dict) and value.keys() == {"media_type", "data"}
             and value["media_type"] == media, f"expected file with media type {media}")
    data = value["data"]
    _require(isinstance(data, str) and 0 < len(data) <= 4 * ((MAX_FILE_BYTES + 2) // 3),
             "expected nonempty base64 file within the size limit")
    try:
        raw = b64decode(data, validate=True)
    except (Base64Error, ValueError) as error:
        raise ExecutionError("invalid base64 file data") from error
    _require(0 < len(raw) <= MAX_FILE_BYTES, "file exceeds the size limit")
    return raw


def _check_files(value, media_types):
    _require(isinstance(value, list) and 0 < len(value) <= MAX_FILES,
             f"请选择 1 至 {MAX_FILES} 个文件。")
    size = 0
    for file in value:
        _require(isinstance(file, dict) and file.get("media_type") in media_types,
                 "文件类型须为 " + "、".join(media_types) + "。")
        size += len(_file_bytes(file, file["media_type"]))
        _require(size <= MAX_FILES_BYTES, "所选文件总大小超过 20 MiB。")


def _check_value(program, value, kind, *, path=None):
    if "|" in kind:
        for alternative in kind.split("|"):
            try:
                _check_value(program, value, alternative.strip())
                return
            except ExecutionError:
                continue
        raise ExecutionError(f"value does not match {kind}")
    if kind in ("Text", "NonemptyText"):
        if not isinstance(value, str) or (kind == "NonemptyText" and not value.strip()):
            description = "非空文本" if kind == "NonemptyText" else "文本"
            raise ExecutionError(f"{path or kind} 需要{description}。")
        # PostgreSQL JSONB cannot store U+0000 or unpaired UTF-16 surrogates.
        if "\x00" in value or re.search(r"[\ud800-\udfff]", value):
            raise ExecutionError(f"{path or kind} 包含无法保存的空字符或无效 Unicode 字符。")
        return
    if kind.startswith(("Event<", "Ref<", "Accepted<")):
        actual = value.get("$type") if isinstance(value, dict) else None
        event = kind == "Event<review>" and isinstance(actual, str) and actual.startswith("Event<review.")
        _require(actual == kind or event, f"expected {kind}, got {actual}")
        return
    declaration = program["types"][kind]
    if "enum" in declaration:
        _require(isinstance(value, str) and value in declaration["enum"],
                 f"{path or kind}: expected one of {declaration['enum']}")
    elif "record" in declaration:
        fields = declaration["record"]
        label = path or kind
        if not isinstance(value, dict):
            raise ExecutionError(f"{label} 需要包含字段 {', '.join(sorted(fields))} 的对象。")
        if value.keys() != fields.keys():
            details = []
            missing = sorted(fields.keys() - value.keys())
            if missing:
                details.append("缺少字段 " + ", ".join(missing))
            extra = len(value.keys() - fields.keys())
            if extra:
                details.append(f"多出 {extra} 个未声明字段")
            raise ExecutionError(label + "：" + "，".join(details) + "。")
        for field, dtype in fields.items():
            _check_value(program, value[field], dtype, path=f"{label}.{field}")
    elif "list" in declaration:
        _require(isinstance(value, list) and len(value) <= 128, f"{path or kind}: expected at most 128 items")
        for index, item in enumerate(value):
            _check_value(program, item, declaration["list"], path=f"{path or kind}[{index}]")
    elif "file_media" in declaration:
        _file_bytes(value, declaration["file_media"])
    elif "files_media" in declaration:
        _check_files(value, declaration["files_media"])
    else:
        _require(isinstance(value, dict) and value.get("type") == kind and
                 value.get("tag") == declaration["tag"], f"expected candidate {kind}")


def _data_type(program, kind):
    declaration = program["types"].get(kind, {})
    return kind in ("Text", "NonemptyText") or bool({"record", "file_media", "files_media", "enum", "list"} & declaration.keys())


def _frame(program, workflow, inputs):
    definition = program["workflows"][workflow]
    _require(isinstance(inputs, dict), f"{workflow}: inputs must be an object")
    args = dict(inputs)
    for name, kind in definition["inputs"].items():
        if isinstance(kind, dict) and name not in args and "default" in kind:
            args[name] = kind["default"]
    _require(args.keys() == definition["inputs"].keys(), f"{workflow}: input names do not match")
    for name, kind in definition["inputs"].items():
        if isinstance(kind, dict):
            _require(args[name] in kind["enum"], f"{name}: expected one of {kind['enum']}")
        else:
            _check_value(program, args[name], kind)
    return {"workflow": workflow, "pc": definition["entry_pc"], "inputs": args, "ports": {}}


def initialize(program, inputs):
    """Freeze the caller's data and create a root frame for a trusted compiled artifact."""
    _check_program(program)
    entry = program["application"]["entry"]
    for kind in program["workflows"][entry]["inputs"].values():
        _require(isinstance(kind, dict) or _data_type(program, kind), "entry requires plain data inputs")
    frame = _frame(program, entry, deepcopy(inputs))
    selected_partition(program, entry, frame["inputs"])
    _require(frame["pc"] == program["entry_pc"], "invalid entry address")
    return {"program_sha256": program["program_sha256"], "inputs": frame["inputs"],
            "status": "running", "stack": [frame], "wait": None, "event": None, "result": None}


def _read(frame, expression, outputs=None):
    _require(isinstance(expression, str) and expression.startswith("$"), "expected a port reference")
    name, *fields = expression[1:].split(".")
    if name == "in":
        value = frame["inputs"]
    elif outputs is not None and name in outputs:
        value = outputs[name]
    else:
        value = frame["ports"][name]
    for field in fields:
        if isinstance(value, dict) and str(value.get("$type", "")).startswith("Ref<"):
            value = value["value"]
        value = value[field]
    return value


def _jump(frame, edge, outputs=None):
    # All expressions resolve in the old frame, before any destination ports are set.
    ports = {name: _read(frame, expr, outputs) for name, expr in edge["args"].items()}
    frame["pc"], frame["ports"] = edge["pc"], ports


def _row(program, frame):
    pc = frame["pc"]
    _require(type(pc) is int and 0 <= pc < len(program["instructions"]), "invalid instruction address")
    row = program["instructions"][pc]
    _require(row["pc"] == pc and row["workflow"] == frame["workflow"], "invalid frame instruction")
    return row


def _payload_bytes(program, kind, payload):
    _check_value(program, payload, kind)
    if isinstance(payload, str):
        return payload.encode("utf-8")
    declaration = program["types"][kind]
    if "file_media" in declaration:
        return _file_bytes(payload, declaration["file_media"])
    return canonical_json(payload).encode("utf-8")


def _wait(program, state, frame, spec, run_id, bindings):
    subject = spec["subject"]
    kind = subject["type"]
    declaration = program["types"][kind]
    source = _read(frame, subject["source"])
    _check_value(program, source, declaration["source"])
    payload = _read(frame, subject["payload"])
    digest = sha256(_payload_bytes(program, declaration["payload"], payload)).hexdigest()
    candidate_id = str(uuid4())
    binding = {"instance_id": run_id, "wait_id": str(uuid4()), "candidate_id": candidate_id,
               "source_revision": source["revision_id"], "payload_sha256": digest}
    candidate = {"type": kind, "tag": declaration["tag"], "candidate_id": candidate_id,
                 "source": source, "payload": payload}
    state.update(status="waiting", event=None, wait={"binding": binding, "candidate": candidate,
                                                   "form": spec["form"]})
    if "interaction" in spec:
        state["wait"]["interaction"] = deepcopy(spec["interaction"])
    if "channel" in spec:
        alias = spec["channel"]
        effects = set(program["resources"][alias]["effects"])
        _require(all(effects <= set(selected_partition(program, f["workflow"], f["inputs"])["effects"])
                     for f in state["stack"]), "task channel exceeds the active effect declaration")
        provider = bindings.get(alias)
        _require(provider is not None and provider.interface == "human.task.open@1",
                 f"{alias}: task channel is not available")
        interaction = spec.get("interaction", {})
        recipient = interaction.get("role") or interaction.get("actor", "owner")
        args = {"binding": deepcopy(binding), "recipient": recipient, "label": interaction.get("label", ""),
                "actions": list(interaction.get("actions", program["review"]["actions"]))}
        for name, kind in program["resources"][alias]["inputs"].items():
            _check_value(program, args[name], kind)
        # Local channels construct a task reference within the waiting transaction.
        # The authenticated form and candidate remain owned by the stored wait.
        ticket = provider.invoke(prompt=None, args=args)
        _check_value(program, ticket, "NonemptyText")
        state["wait"]["task"] = {"channel": alias, "reference": ticket}



def resume(program, state, validated_action):
    """Advance the stored AWAIT using an action authenticated against its current wait."""
    _require(state["status"] == "waiting" and isinstance(validated_action, ValidatedAction),
             "expected a waiting instance and a verified action")
    _require(state["program_sha256"] == program["program_sha256"], "execution program changed")
    wait = state["wait"]
    _require(validated_action.binding == wait["binding"], "action is bound to another candidate or wait")
    frame = state["stack"][-1]
    row = _row(program, frame)
    _require(row["op"] == "AWAIT" and row["operand"]["form"] == wait["form"], "invalid wait checkpoint")
    interaction = row["operand"].get("interaction")
    _require(interaction == wait.get("interaction"), "wait assignment differs from its compiled instruction")
    if interaction is not None:
        _require(validated_action.kind in interaction["actions"], "action is not offered at the current wait")
    event = {"$type": f'Event<{wait["form"]}.{validated_action.kind}>', "event_id": str(uuid4()),
             "form": wait["form"], "action": validated_action.kind, "fields": dict(validated_action.fields),
             "actor_id": validated_action.actor_id, "channel": validated_action.channel,
             "subject": wait["candidate"], "binding": wait["binding"]}
    if interaction is not None:
        event["participant"] = interaction["actor"]
    _jump(frame, row["next"], {"event": event})
    state.update(status="running", event=event, wait=None)


def _check_event_args(rule, args, event):
    _require(event and (rule["form"], rule["action"]) == (event["form"], event["action"]),
             "subworkflow requires the current review event")
    for name, path in rule["args"].items():
        value = event
        for field in path.split("."):
            value = value[field]
        _require(args[name] == value, f"{name}: input differs from the reviewed event")


def _resource(program, binding, frame, spec, args, location, invoke_model, trace_offline):
    alias = spec["target"]
    resource = program["resources"][alias]
    model = model_resource(resource)
    interface = resource.get("interface", "core.text")
    _require(binding is not None and binding.interface == interface, f"{alias}: missing compatible binding")
    prompt = program["prompts"][spec["prompt"]] if model else None
    if not model:
        _require(args.keys() == resource["inputs"].keys(), f"{alias}: incorrect resource arguments")
    for name, value in args.items():
        if model and isinstance(value, (dict, list)):
            _check_files(value if isinstance(value, list) else [value], MODEL_IMAGE_MEDIA)
        else:
            _check_value(program, value, "Text" if model else resource["inputs"][name])
    # Adapters never receive a mutable reference to the interpreter's state.
    kind = spec["result"]["type"] if model else resource["output"]
    if model and isinstance(binding, OfflineBinding) and binding.accepts_output_fields:
        fields = program["types"][kind]["record"]
        result = binding.invoke(prompt=prompt, args=deepcopy(args), output_fields=dict(fields))
    elif model and hasattr(binding, "invoke_record"):
        _require(invoke_model is not None, "workspace model calls require a durable call receipt")
        try:
            row = _row(program, frame)
            result = invoke_model(binding, location, prompt, deepcopy(args), kind, program["types"],
                                  workflow=row["workflow"], node=row["node"])
        except ExecutionError as error:
            if error.code != "model_response_invalid":
                raise
            message = str(error)
            fields = sorted(program["types"][kind]["record"])
            if message == f"{kind}: expected precisely fields {fields}":
                message = f"{kind} 要求的字段为 {', '.join(fields)}，上次返回的字段不匹配。"
            raise ExecutionError(f"节点 {row['workflow']} / {row['node']} 需要 {kind}。{message}",
                                 code=error.code, failed_call_id=error.failed_call_id) from error
    else:
        result = binding.invoke(prompt=prompt, args=deepcopy(args))
    result = deepcopy(result)
    _check_value(program, result, kind)
    if model and isinstance(binding, OfflineBinding) and trace_offline is not None:
        row = _row(program, frame)
        trace_offline(row["workflow"], row["node"], prompt, args, result)
    if not model:
        _require(_data_type(program, kind), "a plugin may only return data")
        if "result" not in spec:
            return result
    lineage = spec["result"].get("derived_from")
    parent = _read(frame, lineage)["revision_id"] if lineage else None
    return {"$type": f"Ref<{kind}>", "revision_id": str(uuid4()), "derived_from": parent, "value": result}


def _accept(program, state, frame, spec):
    evidence = _read(frame, spec["evidence"])
    candidate = _read(frame, spec["candidate"])
    policy = program["policies"][spec["policy"]]
    participant = "reviewer" if policy["actor"] == "workspace.reviewer" else "owner"
    _require(state["event"] is not None and evidence == state["event"] and
             evidence["$type"] == f'Event<{policy["event"]}>' and
             evidence.get("participant", "owner") == participant and
             evidence["channel"] == "explicit_confirmation" and candidate == evidence["subject"],
             "acceptance requires the current explicit confirmation and its exact candidate")
    binding = evidence["binding"]
    _require(candidate["candidate_id"] == binding["candidate_id"] and
             candidate["source"]["revision_id"] == binding["source_revision"], "candidate identity mismatch")
    payload_kind = program["types"][candidate["type"]]["payload"]
    digest = sha256(_payload_bytes(program, payload_kind, candidate["payload"])).hexdigest()
    _require(digest == binding["payload_sha256"], "accepted payload differs from the preview")
    state["event"] = None
    return {"$type": f'Accepted<{candidate["type"]}>', "candidate": candidate, "binding": binding,
            "policy": spec["policy"], "actor_id": evidence["actor_id"], "event_id": evidence["event_id"]}


def drive(program, state, bindings, run_id, *, invoke_model=None, trace_offline=None):
    """Run CALL/MATCH/AWAIT/ACCEPT/RETURN until the next durable boundary."""
    _check_program(program)
    _require(state["program_sha256"] == program["program_sha256"], "execution program changed")
    _require(state["status"] == "running", "drive requires a runnable instance")
    stack = state["stack"]
    acceptances = []
    # Cycles without an intervening wait cannot occur in a compiled V1 program.
    visited = set()
    while state["status"] == "running":
        frame = stack[-1]
        location = tuple(f["pc"] for f in stack)
        _require(location not in visited, "instruction cycle without a wait")
        visited.add(location)
        row = _row(program, frame)
        partition = selected_partition(program, frame["workflow"], frame["inputs"])
        _require(frame["pc"] in partition["pcs"], "instruction outside frozen input partition")
        op, spec = row["op"], row["operand"]
        if op == "MATCH":
            _jump(frame, row["cases"][_read(frame, spec)])
        elif op == "AWAIT":
            _wait(program, state, frame, spec, run_id, bindings)
        elif op == "ACCEPT":
            accepted = _accept(program, state, frame, spec)
            acceptances.append(accepted)
            _jump(frame, row["next"], {"accepted": accepted})
        elif op == "CALL":
            target = spec["target"]
            args = {name: _read(frame, ref) for name, ref in spec["args"].items()}
            if "callee_pc" in row:
                child = _frame(program, target, args)
                _require(child["pc"] == row["callee_pc"] and all(f["workflow"] != target for f in stack),
                         "invalid subworkflow entry or recursive call")
                rule = program["workflows"][target].get("requires_event")
                if rule:
                    _check_event_args(rule, args, state["event"])
                stack.append(child)
            else:
                effects = set(program["resources"][target]["effects"])
                _require(all(effects <= set(selected_partition(program, f["workflow"], f["inputs"])["effects"])
                             for f in stack), "resource exceeds the active effect declaration")
                result = _resource(program, bindings.get(target), frame, spec, args, location, invoke_model, trace_offline)
                _jump(frame, row["next"], {"out": result})
        elif op == "RETURN":
            result = _read(frame, spec)
            _check_value(program, result, partition["output"])
            stack.pop()
            if stack:
                caller = stack[-1]
                _jump(caller, _row(program, caller)["next"], {"out": result})
            else:
                state.update(status="completed", result=result, event=None)
        else:
            raise ExecutionError(f"unknown instruction {op}")
    return acceptances
