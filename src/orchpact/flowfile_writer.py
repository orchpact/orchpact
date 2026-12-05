"""Render a compiler-validated V1 workflow definition in canonical Orchflow syntax."""

from collections import deque
import json
import re

from .flowfile_reader import BARE_WORD, MAX_BYTES


_RAW_CONTROL = re.compile(r"[\x00-\x09\x0b\x0c\x0e-\x1f\x7f-\x9f]|\r(?!\n)")


def _atom(value):
    if isinstance(value, str):
        if BARE_WORD.fullmatch(value) and value not in ("true", "false"):
            return value
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, (bool, int)):
        return json.dumps(value)
    raise ValueError("Orchflow expects a string, boolean or integer")


def _prompt(text):
    if "\n" in text and '"""' not in text and not text.endswith('"') and not _RAW_CONTROL.search(text):
        return '"""' + text + '"""'
    return json.dumps(text, ensure_ascii=False)


def _value(value, indent):
    if isinstance(value, list):
        return "[" + ", ".join(_value(item, indent) for item in value) + "]"
    if not isinstance(value, dict):
        return _atom(value)
    if not value:
        return "{}"
    fields = [f"{_atom(key)} = {_value(value[key], indent + '  ')}" for key in sorted(value)]
    compact = "{ " + ", ".join(fields) + " }"
    if "\n" not in compact and len(indent) + len(compact) <= 85:
        return compact
    return "{\n" + "\n".join(indent + "  " + field for field in fields) + "\n" + indent + "}"


def _bindings(values):
    return "(" + ", ".join(f"{_atom(name)} = {_atom(values[name])}" for name in sorted(values)) + ")"


def _declaration(header, fields, field_order=()):
    names = [name for name in field_order if name in fields]
    names.extend(sorted(fields.keys() - set(names)))
    if not names:
        return header + " {}"
    entries = [f"  {_atom(name)} = {_value(fields[name], '  ')}" for name in names]
    return "\n".join([header + " {", *entries, "}"])


def _destination(edge):
    return f"-> {_atom(edge['to'])}{_bindings(edge['args'])}"


def _node_lines(name, node):
    params = _bindings(node["params"]) if "params" in node else ""
    lines = [f"  node {_atom(name)}{params} {{"]
    inside = "    "
    if "CALL" in node:
        call = node["CALL"]
        command = f"CALL {_atom(call['target'])}{_bindings(call['args'])}"
        if "prompt" in call:
            command += " prompt " + _atom(call["prompt"])
        lines.append(inside + command)
        if "result" in call:
            lines.append(inside + "  result " + _value(call["result"], inside + "  "))
    elif "MATCH" in node:
        lines.append(f"{inside}MATCH {_atom(node['MATCH'])} {{")
        for case, edge in sorted(node["cases"].items()):
            lines.append(f"{inside}  {_atom(case)} {_destination(edge)}")
        lines.append(inside + "}")
    elif "AWAIT" in node:
        body = node["AWAIT"]
        lines.append(f"{inside}AWAIT {_atom(body['form'])} {_value(body['subject'], inside)}")
        if "channel" in body:
            lines.append(inside + "  channel " + _atom(body["channel"]))
        if "interaction" in body:
            lines.append(inside + "  interaction " + _value(body["interaction"], inside + "  "))
    elif "ACCEPT" in node:
        body = node["ACCEPT"]
        lines.append(f"{inside}ACCEPT {_atom(body['candidate'])} evidence {_atom(body['evidence'])}"
                     f" policy {_atom(body['policy'])}")
    elif "RETURN" in node:
        lines.append(inside + "RETURN " + _atom(node["RETURN"]))
    else:
        raise ValueError(f"Unknown Orchflow instruction at node {name!r}")
    if "next" in node:
        lines.append(inside + "  " + _destination(node["next"]))
    lines.append("  }")
    return lines


def _flow(name, flow):
    lines = [f"flow {_atom(name)} {{"]
    for field in ("inputs", "output", "effects", "requires_event", "entry"):
        if field in flow:
            lines.append(f"  {field} = {_value(flow[field], '  ')}")
    # Follow control edges from the entry. A sorted traversal makes merges and
    # loops stable even when a database or editor changes object key ordering.
    pending = deque([flow["entry"]])
    visited = set()
    while pending:
        current = pending.popleft()
        if current in visited:
            continue
        visited.add(current)
        node = flow["nodes"][current]
        lines.extend(["", *_node_lines(current, node)])
        if "next" in node:
            pending.append(node["next"]["to"])
        elif "cases" in node:
            pending.extend(edge["to"] for _, edge in sorted(node["cases"].items()))
    lines.append("}")
    return "\n".join(lines)


def render(source: dict) -> str:
    """Serialize a validated source; prompts, optional fields and ordered lists survive exactly."""
    if source.get("format") != "orchpact.v1":
        raise ValueError("Expected an orchpact.v1 source definition")
    is_plugin = "plugin" in source
    app = source["plugin"] if is_plugin else source["application"]
    fields = {key: value for key, value in app.items() if key != "id"}
    sections = [
        "orchflow 1",
        _declaration(("plugin " if is_plugin else "app ") + _atom(app["id"]), fields,
                     ("title", "entry", "input_labels", "exports")),
    ]
    for alias, spec in sorted(source.get("imports", {}).items()):
        sections.append(_declaration("use " + _atom(alias), spec, ("package", "export", "digest")))
    if "budget" in source:
        sections.append(_declaration("budget", source["budget"], ("payer", "scope", "max_credits")))
    if "presentation" in source:
        sections.append(_declaration("presentation", source["presentation"], ("version", "theme", "layout", "fields")))
    for name, spec in sorted(source["types"].items()):
        sections.append(_declaration("type " + _atom(name), spec, ("tag", "source", "payload")))
    for name, spec in sorted(source["resources"].items()):
        sections.append(_declaration("resource " + _atom(name), spec,
                                     ("kind", "interface", "inputs", "output", "effects", "usage", "optional")))
    for name, prompt in sorted(source["prompts"].items()):
        sections.append(f"prompt {_atom(name)} = {_prompt(prompt)}")
    if "review" in source:
        sections.append(_declaration("review", source["review"], ("actor", "subjects", "bind", "actions")))
    if "policies" in source:
        sections.append(_declaration("policies", source["policies"]))
    for name in sorted(source["workflows"], key=lambda item: (item != app.get("entry"), item)):
        sections.append(_flow(name, source["workflows"][name]))
    document = "\n\n".join(sections) + "\n"
    try:
        size = len(document.encode("utf-8"))
    except UnicodeEncodeError as exc:
        raise ValueError("Orchflow text must contain valid Unicode scalar values") from exc
    if size > MAX_BYTES:
        raise ValueError("Orchflow document exceeds 2 MiB")
    return document
