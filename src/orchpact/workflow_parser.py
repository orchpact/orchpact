"""Translate an author's description to inert V1 source. Only the existing compiler issues program digests."""

from copy import deepcopy
import json

from .compiler import CompileError, check_analysis_size, compilation_receipt, compile_workflow
from .schema import TEXT_MODEL_INTERFACE, model_resource, validate
from .machine import ExecutionError


PARSER_PROMPT = (
    "将作者的自然语言流程翻译为完整的 orchpact.v1 JSON 对象，只输出 JSON 源定义。"
    "definition 是当前画布，baseline 是宿主提供的应用契约，plugins 是工作空间已绑定的实际插件别名和接口。"
    "沿用当前定义里已有的资源别名、五条指令的 JSON 形状和未涉及的审阅步骤。"
    "先生成中间内容再据此写作时，用两个独立的模型 CALL，分别在 prompts 声明提示。"
    '例如 A 的返回类型可在 types 声明为 {"record":{"points":"NonemptyText"}}，'
    '其 CALL.result 指定这个类型并使用 "store":"revision"。'
    'A 的 next 可以是 {"to":"B","args":{"outline":"$out.points"}}。'
    'B 声明 params 为 {"outline":"NonemptyText"}，在自己的 CALL.args 里用 "$outline" 读取该值。'
    "节点名称用所在工作流的实际名称，工作流 entry 指向第一步。"
    "使用 CALL、MATCH、AWAIT、ACCEPT、RETURN 和具名端口引用。保留应用输入、交付格式对应的已验收输出、"
    "修订事件与候选绑定、工作流影响上限。可以缩小已有格式选择。"
    "对于 model.text.generate@1 文本模型插件，资源声明使用 kind、interface、effects 和 usage，"
    "每条 CALL 单独指定 args、prompt 和产生记录修订的 result。安装配置不属于运行时入参。"
    '插件只能使用 baseline 中已声明的接口或 plugins 中的真实绑定。若无法满足描述，只返回 {"unsupported":"原因"}。'
    "无需执行、安装、发布或确认任何操作。"
)

# Bound the model response before decoding it.
MAX_SOURCE_BYTES = 2 * 1024 * 1024


def _bound_plugins(catalog):
    bound = {}
    for plugin in catalog["plugins"]:
        fields = ("interface", "effects", "usage")
        if plugin["interface"] != TEXT_MODEL_INTERFACE:
            fields += ("inputs", "output", "types")
        for alias in plugin["bindings"]:
            if catalog["resources"].get(alias, {}).get("status") == "bound":
                bound[alias] = {key: plugin[key] for key in fields}
    return bound


def _call_at(source, target):
    for wf, flow in source["workflows"].items():
        for name, node in flow["nodes"].items():
            if node.get("CALL", {}).get("target") == target:
                return {"workflow": wf, "node": name, "field": "CALL.target", "reference": target}
    return {}


def _resource_error(source, alias, suffix, message):
    path = f"resources.{alias}" + (f".{suffix}" if suffix else "")
    where = _call_at(source, alias)
    if suffix.startswith("inputs.") and where:
        where["field"] = "CALL.args." + suffix.split(".", 1)[1]
    raise CompileError(message, code="resource_contract", source_path=path, **where)


def _resources(source, baseline, bound):
    for alias, spec in source["resources"].items():
        original = baseline["resources"].get(alias)
        if original is None and alias not in bound:
            _resource_error(source, alias, "interface" if spec["kind"] == "plugin" else "kind",
                            f"资源 {alias} 未在应用契约中声明，工作空间也没有该别名的绑定。")
        expected = original if original is not None else {"kind": "plugin", **bound[alias]}
        for key in ("kind", "interface", "inputs", "output", "usage", "effects"):
            if model_resource(expected) and key in ("inputs", "output"):
                continue
            actual, allowed = spec.get(key), expected.get(key)
            if key == "effects":
                matches = set(actual) == set(allowed)
            else:
                matches = actual == allowed
            if not matches:
                field = key
                if key == "inputs" and isinstance(actual, dict) and isinstance(allowed, dict):
                    port = next(name for name in sorted(actual.keys() | allowed.keys())
                                if actual.get(name) != allowed.get(name))
                    field = "inputs." + port
                _resource_error(source, alias, field, f"资源 {alias} 的 {field} 与已知契约不符，预期 {allowed}，收到 {actual}。")
        if expected["kind"] == "plugin" and not model_resource(expected):
            # Validate every nominal type reachable from the installed or declared interface.
            types = baseline["types"] if original is not None else bound[alias]["types"]
            pending = [*expected["inputs"].values(), expected["output"]]
            seen = set()
            while pending:
                name = pending.pop()
                if name in seen or name not in types:
                    continue
                seen.add(name)
                if source["types"].get(name) != types[name]:
                    raise CompileError(f"资源 {alias} 依赖的类型 {name} 与原契约不符。", code="resource_contract",
                                       source_path=f"types.{name}", **_call_at(source, alias))
                pending.extend(types[name].get("record", {}).values())


def validate_resource_contract(definition, baseline, catalog, *, allow_unbound_optional=False):
    """Check authored resources against host declarations and workspace bindings before compiling."""
    validate(definition)
    bound = _bound_plugins(catalog)
    if allow_unbound_optional:
        # A declaration is portable. The executor obtains authority separately for the selected branch.
        from .plugins import compatible
        optional = {}
        for name, item in definition["resources"].items():
            if (item["kind"] != "plugin" or not item.get("optional") or name in baseline["resources"] or
                    name in bound or catalog["resources"].get(name, {}).get("status", "unbound") != "unbound"):
                continue
            matches = [plugin for plugin in catalog["plugins"] if plugin["interface"] == item["interface"]]
            if matches and not any(compatible(plugin, item, definition["types"]) for plugin in matches):
                _resource_error(definition, name, "interface", f"可选资源 {name} 的端口或影响与已安装插件不兼容。")
            optional[name] = item
        if optional:
            baseline = {"resources": {**baseline["resources"], **optional},
                        "types": {**definition["types"], **baseline["types"]}}
    _resources(definition, baseline, bound)


def _ensure(condition, path, message):
    if not condition:
        raise CompileError(message, source_path=path, code="authoring_contract")


def _author_contract(source, base, bound):
    _ensure(source["application"]["id"] == base["application"]["id"], "application.id", "草稿必须属于当前应用。")
    if "budget" in base:
        _ensure("budget" in source and source["budget"]["max_credits"] <= base["budget"]["max_credits"],
                "budget.max_credits", "草稿必须保留原付款人的预算限制。")
    else:
        _ensure("budget" not in source, "budget", "生成的草稿不能自行添加计费约束。")
    review, expected_review = source.get("review", {}), base.get("review", {})
    same_review = all(review.get(k) == expected_review.get(k) for k in ("actor", "actions", "bind"))
    _ensure(same_review and set(review.get("subjects", ())) <= set(expected_review.get("subjects", ())), "review",
            "模型不能改写宿主的候选与审阅事件契约。")
    _ensure(source.get("policies", {}) == base.get("policies", {}), "policies", "模型不能改写宿主的确认策略。")
    pending = list(review.get("subjects", ()))
    seen = set()
    while pending:
        name = pending.pop()
        if name in seen or name not in base["types"]:
            continue
        seen.add(name)
        spec = base["types"][name]
        _ensure(source["types"].get(name) == spec, "types." + name, "候选的格式与验收类型必须保留。")
        if "tag" in spec:
            pending.extend((spec["payload"], spec["source"][4:-1]))
        pending.extend(spec.get("record", {}).values())
    entry = source["application"]["entry"]
    flow = source["workflows"][entry]
    original = base["workflows"][base["application"]["entry"]]
    path = f"workflows.{entry}"
    _ensure(flow["inputs"].keys() == original["inputs"].keys(), path + ".inputs", "入口参数必须与应用表单一致。")
    for name, required in original["inputs"].items():
        actual = flow["inputs"][name]
        loc = path + ".inputs." + name
        if not isinstance(required, dict):
            _ensure(actual == required, loc, f"应用输入 {name} 的类型已改变。")
            continue
        _ensure(isinstance(actual, dict) and set(actual["enum"]) <= set(required["enum"]),
                loc, f"应用输入 {name} 只能从已声明的选项中选取。")
        for value in actual["enum"]:
            old = required.get("requires", {}).get(value)
            new = actual.get("requires", {}).get(value)
            if old != new:
                _ensure(old and new and base["resources"][old].get("interface")
                        and base["resources"][old].get("interface") == source["resources"][new].get("interface"),
                        loc + ".requires." + value, f"选项 {value} 的资源要求已改变。")
    expected = original["output"]
    if isinstance(expected, dict):
        selector = expected["by_input"]
        expected = {"by_input": selector, "cases": {v: expected["cases"][v] for v in flow["inputs"][selector]["enum"]}}
    _ensure(flow["output"] == expected, path + ".output", "交付类型必须符合用户选择和已验收输出契约。")

    known_interfaces = {s.get("interface") for s in base["resources"].values()}
    added_effects = {e for alias, manifest in bound.items() if alias in source["resources"]
                     and manifest["interface"] not in known_interfaces for e in manifest["effects"]}
    for name, part in source["workflows"].items():
        template = original if name == entry else base["workflows"].get(name)
        if template is None:
            # The compiler enforces a new child's effect ceiling at each call site.
            continue
        loc = f"workflows.{name}"
        _ensure(part.get("requires_event") == template.get("requires_event"), loc + ".requires_event",
                "不能改写子流程绑定稿件和意见的事件契约。")
        ceiling = set(template["effects"]["allow"]) | added_effects
        effects = part["effects"]
        _ensure(set(effects["allow"]) <= ceiling, loc + ".effects.allow", "草稿超出工作流的无条件影响上限。")
        for cond, additions in effects.get("when", {}).items():
            allowed = ceiling | set(template["effects"].get("when", {}).get(cond, []))
            _ensure(set(additions) <= allowed, loc + ".effects.when." + cond, "草稿超出该分支的影响上限。")


def validate_authoring_contract(definition, baseline, catalog):
    """In addition to genuine resources, model proposals must fit the host application's contract."""
    validate(definition)
    bound = _bound_plugins(catalog)
    _resources(definition, baseline, bound)
    _author_contract(definition, baseline, bound)


def _location(error):
    diagnostic = dict(error.diagnostic)
    if diagnostic.get("source_path"):
        return diagnostic
    edge = diagnostic.get("edge")
    if edge:
        path = f"workflows.{edge['workflow']}.nodes.{edge['node']}"
        path += ".next" if edge["branch"] is None else ".cases." + edge["branch"]
        diagnostic["source_path"] = path + (".args." + edge["port"] if edge.get("port") else "")
    elif diagnostic.get("workflow") and diagnostic.get("node"):
        path = f"workflows.{diagnostic['workflow']}.nodes.{diagnostic['node']}"
        diagnostic["source_path"] = path + ("." + diagnostic["field"] if diagnostic.get("field") else "")
    return diagnostic


def _decode(raw):
    if not isinstance(raw, str):
        raise ValueError("文本模型必须返回单个完整的 JSON 源定义。")
    if len(raw.encode("utf-8")) > MAX_SOURCE_BYTES:
        raise ValueError("模型返回的源定义超过 2 MiB。")

    def unique(pairs):
        value = {}
        for key, item in pairs:
            if key in value:
                raise ValueError(f"模型输出包含重复的 JSON 字段 {key}。")
            value[key] = item
        return value

    def invalid_number(token):
        raise ValueError(f"无效的 JSON 数值 {token}。")

    try:
        value = json.loads(raw, object_pairs_hook=unique, parse_constant=invalid_number)
    except json.JSONDecodeError as error:
        raise ValueError(f"文本模型未返回完整 JSON（第 {error.lineno} 行，第 {error.colno} 列）。") from error
    if isinstance(value, dict) and value.keys() == {"unsupported"} and isinstance(value["unsupported"], str):
        raise ValueError(value["unsupported"][:1000] or "模型无法表达这个流程。")
    return value


def parse_workflow(model, description, definition, catalog, *, baseline=None):
    """Return an editable proposed source and compiler diagnostics without running or publishing it."""
    baseline = definition if baseline is None else baseline
    result = {"definition": None, "diagnostics": [], "program_sha256": None, "instruction_count": None, "requirements": []}
    try:
        if not isinstance(description, str) or not description.strip():
            raise ValueError("请填写流程描述。")
        if model is None or model.interface != "core.text":
            raise ValueError("宿主未配置用于解析的文本模型。")
        args = {"description": description, "definition": definition, "baseline": baseline, "plugins": _bound_plugins(catalog)}
        raw = model.invoke(prompt=PARSER_PROMPT, args=deepcopy(args))
        source = _decode(raw)
        validate(source, allow_unresolved_calls=True)
        check_analysis_size(source)
        try:
            _resources(source, baseline, args["plugins"])
        except CompileError as resource_error:
            # Keep the resource coordinate even if the model also raised a trust ceiling.
            try:
                _author_contract(source, baseline, args["plugins"])
            except CompileError as contract_error:
                result["diagnostics"] = [_location(resource_error), _location(contract_error)]
                return result
            result["definition"] = source
            raise
        _author_contract(source, baseline, args["plugins"])
        result["definition"] = source
        program = compile_workflow(source)
        result.update(compilation_receipt(program))
    except CompileError as error:
        result["diagnostics"] = [_location(error)]
    except ExecutionError:
        raise
    except (ValueError, RecursionError) as error:
        result.update(definition=None, diagnostics=[{"code": "parser_output", "source_path": "model.output",
                                                      "message": str(error) or "文本模型未返回可读取的工作流。"}])
    return result
