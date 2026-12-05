"""Structural checks for the JSON source language. Diagnostics use source paths."""

import re

from .review import BIND_FIELDS


class CompileError(ValueError):
    """A source definition cannot be published. Source coordinates are independent of wording."""

    def __init__(self, message, **location):
        super().__init__(message)
        self.diagnostic = {"message": message, "workflow": None, "node": None, **location}

    def locate(self, **location):
        for key, value in location.items():
            if self.diagnostic.get(key) is None and value is not None:
                self.diagnostic[key] = value

    def prefixed(self, prefix):
        location = {k: v for k, v in self.diagnostic.items() if k != "message"}
        return CompileError(f"{prefix}: {self}", **location)


IDENT = r"[A-Za-z_][A-Za-z0-9_]*"
NAME = r"[A-Za-z][A-Za-z0-9_-]*"
PINNED = rf"{NAME}(?:\.{NAME})*@[1-9][0-9]*"
PATH = rf"{IDENT}(?:\.{IDENT})*"
MEDIA_TYPE = r"[\w.+-]+/[\w.+-]+"
MODEL_IMAGE_MEDIA = ("image/jpeg", "image/png")
SCALARS = {"Text", "NonemptyText"}
OPS = {"CALL", "MATCH", "AWAIT", "ACCEPT", "RETURN"}


def require(ok, path, message):
    if not ok:
        raise CompileError(f"{path}: {message}", source_path=path)


def obj(value, path):
    require(isinstance(value, dict) and all(isinstance(k, str) for k in value), path, "expected an object with string keys")
    return value


def keys(value, path, required, optional=()):
    obj(value, path)
    missing = set(required) - value.keys()
    extra = value.keys() - set(required) - set(optional)
    require(not missing, path, f"missing fields {sorted(missing)}")
    require(not extra, path, f"unknown fields {sorted(extra)}")


def string(value, path, pattern=None):
    require(isinstance(value, str) and value.strip(), path, "expected a nonempty string")
    if pattern is not None:
        require(re.fullmatch(pattern, value), path, f"invalid name or expression {value!r}")
    return value


def strings(value, path, *, pattern=None, nonempty=False):
    require(isinstance(value, list), path, "expected an array")
    for entry in value:
        string(entry, path, pattern)
    require(len(value) == len(set(value)), path, "duplicate values")
    require(not nonempty or value, path, "expected a nonempty array")
    return set(value)


def named(value, path, pattern=IDENT):
    for name, item in obj(value, path).items():
        string(name, path, pattern)
        yield name, item, f"{path}.{name}"


def expr(value, path):
    return string(value, path, rf"\${PATH}")


def expressions(mapping, path):
    for _, value, item in named(mapping, path):
        expr(value, item)


TEXT_MODEL_INTERFACE = "model.text.generate@1"


def require_plugin_models(source):
    """New applications acquire model access only through installed workspace grants."""
    resources = source.get("resources")
    if isinstance(resources, dict):
        for name, spec in resources.items():
            if isinstance(spec, dict) and spec.get("kind") == "core.text":
                raise CompileError(f"资源 {name} 使用历史接口 core.text。请声明并绑定 {TEXT_MODEL_INTERFACE} 插件。",
                                   source_path=f"resources.{name}.kind", code="legacy_model_resource")


def model_resource(resource):
    return resource.get("kind") == "core.text" or (
        resource.get("kind") == "plugin" and resource.get("interface") == TEXT_MODEL_INTERFACE)


def validate(source: dict, *, allow_unresolved_calls=False) -> None:
    """Structural checks; an authoring preview can retain an unresolved CALL for diagnosis."""
    path = "program"
    keys(source, path, ("format", "application", "types", "resources", "prompts", "workflows"), ("budget", "review", "policies", "presentation"))
    require(source["format"] == "orchpact.v1", "format", "unsupported source format")
    for name in ("types", "resources", "prompts", "workflows"):
        obj(source[name], name)
    keys(source["application"], "application", ("id", "entry"), ("title", "input_labels"))
    string(source["application"]["id"], "application.id", NAME)
    entry = string(source["application"]["entry"], "application.entry", PINNED)
    require(entry in source["workflows"], "application.entry", "unknown workflow")
    if "title" in source["application"]:
        string(source["application"]["title"], "application.title")
    if "budget" in source:
        budget = source["budget"]
        keys(budget, "budget", ("payer", "scope", "max_credits"))
        require(budget["payer"] == "instance.original_payer" and budget["scope"] == "instance_and_descendants", "budget", "expected one original payer and shared instance budget")
        require(type(budget["max_credits"]) is int and budget["max_credits"] > 0, "budget.max_credits", "expected positive integer credits")
    validator = _Declarations(source, allow_unresolved_calls=allow_unresolved_calls)
    validator.types()
    validator.review()
    validator.resources()
    for wf, spec, path in named(source["workflows"], "workflows", PINNED):
        try:
            validator.workflow(wf, spec, path)
        except CompileError as error:
            error.locate(workflow=wf)
            raise
    require("requires_event" not in source["workflows"][entry], "application.entry", "entry cannot require an already-authenticated event")
    for name, label, field in named(source["application"].get("input_labels", {}), "application.input_labels"):
        require(name in source["workflows"][entry]["inputs"], field, "unknown entry input")
        string(label, field)

    if "presentation" in source:
        view = source["presentation"]
        keys(view, "presentation", ("version",), ("theme", "layout", "fields"))
        require(type(view["version"]) is int and view["version"] == 1, "presentation.version", "unsupported view version")
        require(view.get("theme", "default") in ("default", "contrast"), "presentation.theme", "unknown theme")
        require(view.get("layout", "stack") in ("stack", "columns"), "presentation.layout", "unknown layout")
        inputs = source["workflows"][entry]["inputs"]
        for name, widget, field in named(view.get("fields", {}), "presentation.fields"):
            require(name in inputs, field, "unknown entry input")
            require(inputs[name] in ("Text", "NonemptyText") and widget in ("line", "multiline"),
                    field, "expected a text input and line or multiline widget")


class _Declarations:
    def __init__(self, source, *, allow_unresolved_calls=False):
        self.s = source
        self.allow_unresolved_calls = allow_unresolved_calls
        self.records = set()
        self.files = set()
        self.enums = set()
        self.lists = set()
        self.candidates = set()
        self.text_records = set()

    def types(self):
        for name, desc, path in named(self.s["types"], "types"):
            require(name not in SCALARS | {"Event", "Accepted", "Ref"}, path, "reserved type name")
            obj(desc, path)
            if "record" in desc:
                keys(desc, path, ("record",))
                obj(desc["record"], path + ".record")
                self.records.add(name)
            elif "list" in desc:
                keys(desc, path, ("list",))
                self.lists.add(name)
            elif "file_media" in desc:
                keys(desc, path, ("file_media",))
                string(desc["file_media"], path, MEDIA_TYPE)
                self.files.add(name)
            elif "files_media" in desc:
                keys(desc, path, ("files_media",))
                strings(desc["files_media"], path + ".files_media", pattern=MEDIA_TYPE, nonempty=True)
                self.files.add(name)
            elif "enum" in desc:
                keys(desc, path, ("enum",))
                strings(desc["enum"], path + ".enum", pattern=NAME, nonempty=True)
                self.enums.add(name)
            else:
                keys(desc, path, ("tag", "source", "payload"))
                self.candidates.add(name)
        tags = set()
        for name, desc, path in named(self.s["types"], "types"):
            if name in self.records:
                for _, kind, field in named(desc["record"], path + ".record"):
                    self.data_type(kind, field)
            elif name in self.lists:
                item = string(desc["list"], path + ".list")
                flat_record = item in self.records and all(
                    isinstance(field, str) and field in SCALARS for field in self.s["types"][item]["record"].values())
                require(item in SCALARS or flat_record, path + ".list", "expected text or a flat text record")
            elif name in self.candidates:
                tag = string(desc["tag"], path + ".tag", NAME)
                require(tag not in tags, path, "duplicate candidate tag")
                tags.add(tag)
                self.reference_type(desc["source"], path + ".source")
                self.data_type(desc["payload"], path + ".payload")

    def data_type(self, kind, path):
        string(kind, path)
        require(kind in SCALARS | self.records | self.files | self.lists | self.enums, path, f"expected a data type, got {kind!r}")

    def reference_type(self, kind, path):
        string(kind, path)
        require(kind in {f"Ref<{t}>" for t in self.records}, path, f"expected a record revision, got {kind!r}")

    def model_record(self, kind, path, ancestors=()):
        if kind in self.text_records:
            return
        require(kind not in ancestors, path, f"recursive text model result through {kind}")
        for name, field_type in self.s["types"][kind]["record"].items():
            if field_type in SCALARS:
                continue
            field_path = f"{path}.{name}"
            require(field_type in self.records, field_path, f"text model cannot produce {field_type}")
            self.model_record(field_type, field_path, (*ancestors, kind))
        self.text_records.add(kind)

    def contains_file(self, kind):
        pending = [kind]
        seen = set()
        while pending:
            current = pending.pop()
            if current in self.files:
                return True
            if current in self.records and current not in seen:
                seen.add(current)
                pending.extend(self.s["types"][current]["record"].values())
        return False

    def port_type(self, kind, path):
        string(kind, path)
        legal = SCALARS | self.records | self.files | self.lists | self.candidates | self.enums
        legal |= {f"Ref<{t}>" for t in self.records} | {f"Accepted<{t}>" for t in self.candidates}
        if "review" in self.s:
            legal |= {"Event<review>"} | {f"Event<review.{a}>" for a in self.s["review"]["actions"]}
        parts = [p.strip() for p in kind.split("|")]
        require(len(parts) == len(set(parts)) and set(parts) <= legal, path, f"invalid port type {kind!r}")

    def review(self):
        policies = obj(self.s.get("policies", {}), "policies")
        if "review" not in self.s:
            require(not policies, "policies", "acceptance policies require a review declaration")
            return
        review = self.s["review"]
        keys(review, "review", ("actor", "subjects", "bind", "actions"))
        require(review["actor"] == "instance.owner", "review.actor", "expected instance.owner")
        require(strings(review["subjects"], "review.subjects", nonempty=True) <= self.candidates, "review.subjects", "unknown candidate type")
        require(strings(review["bind"], "review.bind") == set(BIND_FIELDS), "review.bind", "requires instance, wait, candidate, source revision and preview digest")
        require(obj(review["actions"], "review.actions"), "review.actions", "expected review actions")
        for _, action, path in named(review["actions"], "review.actions"):
            keys(action, path, ("label", "fields", "via"))
            string(action["label"], path + ".label")
            via = strings(action["via"], path + ".via", nonempty=True)
            require(via <= {"explicit_confirmation", "form", "interpreted_text"}, path, "unknown action channel")
            for _, kind, field in named(action["fields"], path + ".fields"):
                require(string(kind, field) in SCALARS, field, "review fields require text")
        for _, policy, path in named(policies, "policies"):
            keys(policy, path, ("actor", "event", "subject", "require_current_candidate"))
            require(policy["actor"] in ("instance.owner", "workspace.reviewer"), path + ".actor",
                    "policy must identify the owner or a workspace reviewer")
            event = string(policy["event"], path + ".event", rf"review\.{IDENT}").split(".")[1]
            require(event in review["actions"], path, "unknown policy event")
            require(review["actions"][event]["via"] == ["explicit_confirmation"], path, "acceptance requires explicit confirmation")
            require(policy["subject"] == "exact_event_subject" and policy["require_current_candidate"] is True, path, "acceptance requires the exact current event subject")

    def resources(self):
        for _, prompt, path in named(self.s["prompts"], "prompts"):
            string(prompt, path)
        for name, resource, path in named(self.s["resources"], "resources"):
            obj(resource, path)
            if resource.get("kind") == "core.text":
                keys(resource, path, ("kind", "effects", "usage"))
                minimum = {f"model.{name}"}
            elif model_resource(resource):
                keys(resource, path, ("kind", "interface", "effects", "usage"))
                require(resource["usage"] == "request", path + ".usage", "expected request")
                minimum = {"plugin.model"}
            else:
                keys(resource, path, ("kind", "interface", "inputs", "output", "effects", "usage"), ("optional",))
                require(resource["kind"] == "plugin", path, "unknown resource kind")
                string(resource["interface"], path + ".interface", PINNED)
                for _, kind, field in named(resource["inputs"], path + ".inputs"):
                    self.data_type(kind, field)
                self.data_type(resource["output"], path + ".output")
                require(type(resource.get("optional", False)) is bool, path + ".optional", "expected boolean")
                # A workflow may bind the same interface under different local names.
                minimum = set()
                if self.contains_file(resource["output"]):
                    minimum.add("artifact.create")
            effects = strings(resource["effects"], path + ".effects", pattern=PATH)
            if resource["kind"] == "plugin":
                require(any(effect.startswith("plugin.") for effect in effects), path + ".effects",
                        "a plugin must declare its plugin capability")
            require(minimum <= effects, path, f"resource must declare {sorted(minimum)}")
            string(resource["usage"], path + ".usage", IDENT)

    def workflow(self, wf, spec, path):
        keys(spec, path, ("inputs", "output", "effects", "entry", "nodes"), ("requires_event",))
        enums = {}
        for name, kind, field in named(spec["inputs"], path + ".inputs"):
            if isinstance(kind, dict):
                keys(kind, field, ("enum",), ("default", "requires"))
                enums[name] = strings(kind["enum"], field, pattern=NAME, nonempty=True)
                if "default" in kind:
                    require(string(kind["default"], field) in enums[name], field, "default is outside enum")
                for value, alias, cond in named(kind.get("requires", {}), field + ".requires", NAME):
                    require(value in enums[name] and string(alias, cond) in self.s["resources"], cond, "unknown enum value or resource")
            elif isinstance(kind, str) and kind.startswith("Ref<") and wf != self.s["application"]["entry"]:
                self.reference_type(kind, field)
            else:
                self.data_type(kind, field)
        output = spec["output"]
        if isinstance(output, dict):
            keys(output, path + ".output", ("by_input", "cases"))
            field = string(output["by_input"], path + ".output")
            require(field in enums and set(obj(output["cases"], path + ".output.cases")) == enums[field], path + ".output", "output cases must cover the selected enum")
            for key, kind in output["cases"].items():
                self.port_type(kind, path + ".output.cases." + key)
        else:
            self.port_type(output, path + ".output")
        effects = spec["effects"]
        keys(effects, path + ".effects", ("allow",), ("when",))
        strings(effects["allow"], path + ".effects.allow", pattern=PATH)
        for condition, allowed in obj(effects.get("when", {}), path + ".effects.when").items():
            key, sep, value = condition.partition("=")
            require(sep and value in enums.get(key, set()), path + ".effects.when", f"unknown condition {condition}")
            strings(allowed, path + ".effects.when." + condition, pattern=PATH)
        if "requires_event" in spec:
            self.event_requirement(spec["requires_event"], spec["inputs"], path + ".requires_event")
        entry = string(spec["entry"], path + ".entry", IDENT)
        require(entry in obj(spec["nodes"], path + ".nodes"), path + ".entry", "unknown entry node")
        for key, node, loc in named(spec["nodes"], path + ".nodes"):
            try:
                self.node(node, loc)
            except CompileError as error:
                # The schema validator has an exact source field path, including malformed
                # expressions which cannot make it as far as the graph analysis.
                field = error.diagnostic["source_path"].removeprefix(loc).lstrip(".")
                error.locate(workflow=wf, node=key, field=field or None)
                bits = field.split(".")
                branch = bits[1] if bits[0] == "cases" and len(bits) >= 2 else None
                if bits[0] == "next" or branch is not None:
                    edge = node["cases"][branch] if branch is not None else node.get("next")
                    locator = {"workflow": wf, "node": key, "branch": branch}
                    if isinstance(edge, dict) and isinstance(edge.get("to"), str):
                        locator["target"] = edge["to"]
                    if len(bits) >= 2 and bits[-2] == "args":
                        locator["port"] = bits[-1]
                        error.locate(reference=edge["args"][bits[-1]])
                    error.locate(edge=locator)
                elif isinstance(node, dict) and not field and "next" not in node and len(set(node) & OPS) == 1:
                    if set(node) & {"CALL", "AWAIT", "ACCEPT"}:
                        error.locate(edge={"workflow": wf, "node": key, "branch": None, "target": None})
                elif bits[:2] == ["CALL", "args"] and len(bits) == 3:
                    error.locate(reference=node["CALL"]["args"][bits[2]])
                raise
        require(not spec["nodes"][entry].get("params"), path + ".entry", "entry must have no node parameters")

    def event_requirement(self, spec, inputs, path):
        keys(spec, path, ("form", "action", "args"))
        require("review" in self.s, path, "requires_event needs a review declaration")
        actions = self.s["review"]["actions"]
        action = string(spec["action"], path + ".action")
        require(spec["form"] == "review" and action in actions, path, "unknown required review action")
        args = obj(spec["args"], path + ".args")
        require(args and set(args) <= set(inputs), path, "expected projections for input ports")
        for key, projection, loc in named(args, path + ".args"):
            string(projection, loc)
            if projection == "subject.source":
                self.reference_type(inputs[key], loc)
            else:
                _, _, field = projection.partition(".")
                fields = actions[action]["fields"]
                require(projection.startswith("fields.") and field in fields and fields[field] == inputs[key], loc, "unknown or incompatible event projection")

    def node(self, node, path):
        op_set = obj(node, path).keys() & OPS
        require(len(op_set) == 1, path, "expected exactly one of CALL, MATCH, AWAIT, ACCEPT, RETURN")
        op = next(iter(op_set))
        extra = {"MATCH": ("cases",), "RETURN": ()}.get(op, ("next",))
        keys(node, path, (op, *extra), ("params",))
        for name, kind, loc in named(node.get("params", {}), path + ".params"):
            require(name != "in", loc, "reserved input namespace")
            self.port_type(kind, loc)
        body = node[op]
        if op == "CALL":
            self.call(body, path + ".CALL")
        elif op == "AWAIT":
            keys(body, path, ("form", "subject"), ("interaction", "channel"))
            if "channel" in body:
                channel = string(body["channel"], path + ".channel", IDENT)
                resource = self.s["resources"].get(channel, {})
                require(resource.get("interface") == "human.task.open@1"
                        and resource.get("inputs") == {"binding": "TaskBinding", "label": "Text",
                                                       "recipient": "Text", "actions": "TaskActions"}
                        and resource.get("output") == "NonemptyText", path + ".channel",
                        "expected a human.task.open@1 channel binding")
            require(body["form"] == "review" and "review" in self.s, path, "unknown review form")
            if "interaction" in body:
                self.interaction(body["interaction"], path + ".AWAIT.interaction")
            subject = body["subject"]
            keys(subject, path + ".subject", ("type", "source", "payload"))
            require(string(subject["type"], path) in self.s["review"]["subjects"], path, "unsupported review candidate")
            expr(subject["source"], path)
            expr(subject["payload"], path)
        elif op == "ACCEPT":
            keys(body, path, ("evidence", "candidate", "policy"))
            require(string(body["policy"], path) in self.s.get("policies", {}), path, "unknown acceptance policy")
            expr(body["evidence"], path)
            expr(body["candidate"], path)
        else:
            expr(body, path + "." + op)
        if op == "MATCH":
            for _, edge, loc in named(node["cases"], path + ".cases", NAME):
                self.edge(edge, loc)
        elif op != "RETURN":
            self.edge(node["next"], path + ".next")

    def interaction(self, rule, path):
        keys(rule, path, ("actor", "actions", "label"), ("role",))
        require(rule["actor"] in ("owner", "reviewer"), path + ".actor", "expected owner or reviewer")
        if rule["actor"] == "reviewer":
            string(rule.get("role"), path + ".role", IDENT)
        else:
            require("role" not in rule, path + ".role", "an owner interaction cannot assign a reviewer role")
        string(rule["label"], path + ".label")
        actions = strings(rule["actions"], path + ".actions", pattern=IDENT, nonempty=True)
        require(actions <= self.s["review"]["actions"].keys(), path + ".actions", "unknown review action")

    def call(self, body, path):
        keys(body, path, ("target", "args"), ("prompt", "result"))
        alias = string(body["target"], path + ".target")
        expressions(body["args"], path + ".args")
        resource = self.s["resources"].get(alias, {})
        if model_resource(resource):
            keys(body, path, ("target", "args", "prompt", "result"))
            require(string(body["prompt"], path) in self.s["prompts"], path, "unknown prompt")
            result = body["result"]
            keys(result, path + ".result", ("type", "store"), ("derived_from",))
            require(result["store"] == "revision" and string(result["type"], path) in self.records, path, "model output must create a record revision")
            self.model_record(result["type"], path + ".result." + result["type"])
            if "derived_from" in result:
                expr(result["derived_from"], path + ".result.derived_from")
        else:
            if resource.get("kind") == "plugin" and "result" in body:
                keys(body, path, ("target", "args", "result"))
                result = body["result"]
                keys(result, path + ".result", ("type", "store"))
                require(result["store"] == "revision" and result["type"] == resource["output"]
                        and result["type"] in self.records, path + ".result",
                        "a revision must store the plugin's declared record output")
            else:
                keys(body, path, ("target", "args"))
            if not self.allow_unresolved_calls and alias not in self.s["workflows"] and alias not in self.s["resources"]:
                raise CompileError(f"{path}: unknown call target {alias!r}", source_path=path + ".target",
                                   reference=alias, code="unknown_call")

    def edge(self, edge, path):
        keys(edge, path, ("to", "args"))
        string(edge["to"], path + ".to", IDENT)
        expressions(edge["args"], path + ".args")
