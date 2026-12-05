"""A versioned text generation provider using the workspace's private connection."""
from uuid import UUID

from orchpact.chat_completions import generate_record, generate_text
from orchpact.plugins import Plugin


def generate(*, connection, context, prompt, args, output_type, types, request_key, observe_reply=None):
    if output_type is None:
        return generate_text(connection, prompt=prompt, args=args, request_key=request_key, observe_reply=observe_reply)
    return generate_record(connection, prompt=prompt, args=args, output_type=output_type, types=types,
                           request_key=request_key, observe_reply=observe_reply)


def configure(settings):
    connection = settings["connection"]
    prefix = "workspace-model:"
    try:
        if not connection.startswith(prefix) or str(UUID(connection[len(prefix):])) != connection[len(prefix):]:
            raise ValueError
    except ValueError:
        raise ValueError("connection 需要本工作空间已保存的模型配置修订。") from None
    return generate


def provide():
    return Plugin(
        name="文本模型", interface="model.text.generate@1", inputs={}, output="Text", types={},
        effects=("plugin.model",), usage="request", recovery="provider_receipt",
        install_inputs={"connection": {"type": "nonempty_text", "required": True, "label": "模型配置修订"}},
        invoke=generate, configure=configure,
    )
