"""Deterministic checks with typed issues suitable for a workflow decision."""

from functools import partial

from orchpact.plugins import Plugin, PluginError


def _check(field, rule, *, prompt, args):
    value = args["value"].strip()
    reason = ""
    if rule == "nonempty" and not value:
        reason = "该字段不能为空或仅含空白。"
    elif rule == "enum":
        allowed = {item.strip() for item in args["allowed"].splitlines() if item.strip()}
        if not allowed:
            raise PluginError("allowed 至少需要一个枚举值。")
        if value not in allowed:
            reason = "该字段不在允许的选项内。"
    issues = [{"field": field, "reason": reason}] if reason else []
    return {"verdict": "needs_input" if issues else "pass", "issues": issues,
            "field": field if issues else "", "reason": reason}


def _provider(rule, name, interface, inputs):
    return Plugin(
        name=name, interface=interface, inputs=inputs, output="FieldCheck",
        types={"FieldVerdict": {"enum": ["pass", "needs_input"]},
               "FieldIssue": {"record": {"field": "Text", "reason": "Text"}},
               "FieldIssues": {"list": "FieldIssue"},
               "FieldCheck": {"record": {"verdict": "FieldVerdict", "field": "Text",
                                         "reason": "Text", "issues": "FieldIssues"}}},
        effects=("plugin.rules",), usage="check", recovery="replay_safe", invoke=partial(_check, "value", rule),
        install_inputs={"field": {"type": "nonempty_text", "label": "问题字段名称",
                                  "required": False, "default": "value"}},
        configure=lambda config: partial(_check, config["field"], rule),
    )


def provide():
    return _provider("nonempty", "非空文本校验", "fields.rule.check@1", {"value": "Text"})


def enum_provider():
    return _provider("enum", "枚举文本校验", "fields.rule.enum@1", {"value": "Text", "allowed": "NonemptyText"})
