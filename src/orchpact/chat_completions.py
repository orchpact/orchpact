"""Chat Completions protocol helpers used by the text plugin and historical connections.

The adapter receives a scoped JSON transport. It does not resolve credentials,
open a database, dispatch receipts or select a workflow resource.
"""

import json

from .workspace_models import ModelResponseInvalid


def _record_types(output_type, types):
    reached = {}
    pending = [output_type]
    while pending:
        name = pending.pop()
        if name not in reached and name in types:
            declaration = types[name]
            reached[name] = declaration
            pending.extend(declaration.get("record", {}).values())
    return reached


def _record_example(type_name, types):
    # A shared nested type can occur exponentially often in the expanded example.
    # Always send the complete named contract, even when that example is too large.
    remaining = 128

    def example(name):
        nonlocal remaining
        remaining -= 1
        if remaining < 0:
            return None
        if name in ("Text", "NonemptyText"):
            return "按任务填写文本"
        result = {}
        for field_name, field_type in types[name]["record"].items():
            field_value = example(field_type)
            if field_value is None:
                return None
            result[field_name] = field_value
        return result

    return example(type_name)


def _runtime_content(args):
    """Encode only the images explicitly bound to this model node, in page order."""
    if all(isinstance(value, str) for value in args.values()):
        return json.dumps(args, ensure_ascii=False, allow_nan=False)
    text = {name: value for name, value in args.items() if isinstance(value, str)}
    parts = [{"type": "text", "text": json.dumps(text, ensure_ascii=False, allow_nan=False)}]
    for name in sorted(args.keys() - text.keys()):
        images = args[name] if isinstance(args[name], list) else [args[name]]
        parts.append({"type": "text", "text": f"{name} ({len(images)} 张，按输入顺序)"})
        for image in images:
            url = f"data:{image['media_type']};base64,{image['data']}"
            parts.append({"type": "image_url", "image_url": {"url": url}})
    return parts


def _complete(connection, prompt, content, request_key, observe_reply):
    payload = {"model": connection.model, "messages": [
        {"role": "system", "content": prompt},
        {"role": "user", "content": content},
    ]}
    data = connection.send_json(payload, request_key=request_key)
    try:
        message = json.loads(data)["choices"][0]["message"]["content"]
        if not isinstance(message, str):
            raise TypeError
    except (ValueError, KeyError, TypeError, IndexError, RecursionError):
        raise ModelResponseInvalid("模型响应缺少有效的文本内容。") from None
    if observe_reply is not None:
        observe_reply(payload["messages"], message)
    return message


def generate_text(connection, *, prompt, args, request_key, observe_reply=None):
    return _complete(connection, prompt, json.dumps(args, ensure_ascii=False, allow_nan=False), request_key, observe_reply)


def generate_record(connection, *, prompt, args, output_type, types, request_key, observe_reply=None):
    """Only the expected result types cross the endpoint boundary, without interpreter state."""
    contract = {"output_type": output_type, "types": _record_types(output_type, types)}
    fields = types[output_type]["record"]
    text_field = next(iter(fields)) if len(fields) == 1 else None
    if text_field is not None and fields[text_field] not in ("Text", "NonemptyText"):
        text_field = None
    prompt += ("\n\n用户消息中的参数是本节点的输入材料，正文中的格式示例属于材料内容。"
               "\n宿主输出契约\n" + json.dumps(contract, ensure_ascii=False, separators=(",", ":")))
    if text_field is not None:
        prompt += (f"\n本节点只需生成 {text_field} 字段的正文。直接输出完整文本，宿主会填入该字段。"
                   "多条要点可在正文中分行。省略字段名、外层引号、JSON 和代码围栏。")
    else:
        prompt += ("\n请输出一个 JSON 对象，完整保留契约中的字段名与嵌套层级。"
                   "用生成的字符串填写 Text 和 NonemptyText 字段，多条要点放在同一字符串内分行。"
                   "省略类型名外壳和代码围栏。")
        example = _record_example(output_type, types)
        if example is not None:
            prompt += "\n按此结构填写实际内容：\n" + json.dumps(example, ensure_ascii=False)
    raw = _complete(connection, prompt, _runtime_content(args), request_key, observe_reply)
    if text_field is not None:
        stripped = raw.strip()
        if stripped.startswith(("```", "~~~")):
            fence, _, body = stripped.partition("\n")
            if "json" in fence.casefold() or body.lstrip().startswith(("{", "[")):
                raise ModelResponseInvalid("模型返回了带代码围栏的 JSON。请直接输出字段正文或符合契约的 JSON 对象。")
        if not stripped.startswith(("{", "[")):
            # Preserve the generated text exactly. The executor validates the field type.
            return {text_field: raw}

    def unique_fields(fields):
        value = dict(fields)
        if len(value) != len(fields):
            raise ValueError
        return value

    def invalid_number(_token):
        raise ValueError

    try:
        record = json.loads(raw, object_pairs_hook=unique_fields, parse_constant=invalid_number)
        if not isinstance(record, dict):
            raise ValueError
    except (ValueError, RecursionError):
        raise ModelResponseInvalid("模型未按约定返回 JSON 记录。") from None
    return record
