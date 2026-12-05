"""Build stable links to local tasks. The host stores the wait and authenticates replies."""

from urllib.parse import parse_qs, urlencode

from orchpact.plugins import Plugin
from orchpact.review import BIND_FIELDS


def open_task(*, args, prompt):
    binding = args["binding"]
    query = {"run": binding["instance_id"], "wait": binding["wait_id"]}
    if args["recipient"] != "owner":
        query["inbox"] = "1"
    return "?" + urlencode(query)


def receive_task(*, reference, action):
    """Receive a local form reply for the exact original ticket."""
    binding = action["binding"]
    query = parse_qs(reference.removeprefix("?"))
    if query.get("run") != [binding["instance_id"]] or query.get("wait") != [binding["wait_id"]]:
        raise ValueError("此回执与原站内待办不匹配。")
    return action


def provide():
    return Plugin(
        name="站内人工任务", interface="human.task.open@1",
        inputs={"binding": "TaskBinding", "label": "Text", "recipient": "Text", "actions": "TaskActions"},
        output="NonemptyText", types={"TaskBinding": {"record": {name: "NonemptyText" for name in BIND_FIELDS}},
                                     "TaskActions": {"list": "Text"}},
        effects=("plugin.inbox",), usage="request", recovery="replay_safe", invoke=open_task, receive_task=receive_task,
    )
