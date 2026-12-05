"""Check that each action item has an explicit owner in the agreed text format."""

import re

from orchpact.plugins import Plugin


_LINE = re.compile(r"([^|｜]+)[|｜]\s*负责人\s*[:：]\s*([^|｜]*)")
_UNASSIGNED = {"待定", "待补充", "待确认", "待明确", "待分配", "未知", "不详", "无", "未定", "未确定",
               "未明确", "未指定", "未指派", "未分配", "未提及", "tbd", "tba", "unknown", "none", "n/a"}


def check_owners(*, prompt, args):
    items = [line.strip() for line in args["items"].splitlines() if line.strip()]
    if items == ["无行动项"]:
        return "complete"
    if not items:
        return "missing"
    for line in items:
        match = _LINE.fullmatch(line)
        if match is None:
            return "missing"
        task, owner = (field.strip() for field in match.groups())
        if not any(char.isalnum() for char in task) or not any(char.isalnum() for char in owner):
            return "missing"
        if owner.casefold() in _UNASSIGNED:
            return "missing"
    return "complete"


def provide():
    return Plugin(
        name="检查行动项负责人", interface="meeting.owner.check@1",
        inputs={"items": "NonemptyText"}, output="OwnerVerdict",
        types={"OwnerVerdict": {"enum": ["complete", "missing"]}},
        effects=["plugin.owners"], usage="check", invoke=check_owners,
    )
