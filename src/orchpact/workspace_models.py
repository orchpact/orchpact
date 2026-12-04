"""Workspace-owned, immutable text model connections shared by parsing and execution."""

from collections.abc import Callable
from dataclasses import dataclass, field
from http.client import HTTPException
import json
import os
from pathlib import Path
import secrets
import stat
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import UUID, uuid4


class ModelError(ValueError):
    """A safe-to-display configuration or provider error."""


class ModelRequestRejected(ModelError):
    """No generation occurred, or the endpoint explicitly refused authorization."""

    code = "model_request_rejected"


class ModelResponseInvalid(ModelError):
    """The endpoint responded, but its result could not be used as instructed."""

    code = "model_response_invalid"


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _connection(endpoint, model):
    if not isinstance(endpoint, str) or not isinstance(model, str):
        raise ModelError("请填写完整的文本模型端点和模型名称。")
    endpoint, model = endpoint.strip(), model.strip()
    try:
        parts = urlsplit(endpoint)
        port = parts.port
        valid = (parts.scheme in {"http", "https"} and parts.hostname and port != 0
                 and parts.username is None and parts.password is None
                 and not parts.query and not parts.fragment
                 and not any(char.isspace() or ord(char) < 32 or char == "\\" for char in endpoint))
    except ValueError:
        valid = False
    if not valid:
        raise ModelError("请输入完整的 HTTP 或 HTTPS 模型端点，凭据请填入密钥框。")
    if not model or any(not char.isprintable() for char in model):
        raise ModelError("请填写有效的模型名称。")
    return endpoint, model


def _validate_key(key, endpoint):
    if key is not None and (not isinstance(key, str) or len(key) > 8192
                            or any(not 33 <= ord(char) <= 126 for char in key)):
        raise ModelError("模型密钥格式无效。")
    parts = urlsplit(endpoint)
    if key and parts.scheme == "http" and parts.hostname not in {"localhost", "127.0.0.1", "::1"}:
        raise ModelError("携带密钥访问远程模型时需使用 HTTPS。")


def _write_key(directory, key):
    """Publish a private immutable key file before committing its database reference."""
    key_id = uuid4()
    try:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ModelError("模型密钥目录需由宿主用户独占，权限为 0700。")
        fd = os.open(directory / str(key_id), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as output:
            output.write(key.encode("ascii"))
            output.flush()
            os.fsync(output.fileno())
        dir_fd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except OSError:
        raise ModelError("无法在宿主上保存模型密钥。") from None
    return key_id


def _read_key(path):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as source:
            info = os.fstat(source.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_uid != os.getuid()
                    or not 0 < info.st_size <= 8192):
                raise ModelError("模型密钥文件不符合宿主的私有存储要求。")
            return source.read().decode("ascii")
    except (OSError, UnicodeError):
        raise ModelError("无法读取此模型版本的宿主密钥。") from None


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


@dataclass(frozen=True)
class WorkspaceTextModel:
    endpoint: str
    model: str
    implementation_id: str
    key_file: Path | None = field(repr=False)
    observe_reply: Callable | None = field(default=None, compare=False, repr=False)
    interface = "core.text"

    def _complete(self, prompt, args, request_key=None):
        payload = {"model": self.model, "messages": [
            {"role": "system", "content": prompt},
            {"role": "user", "content": json.dumps(args, ensure_ascii=False, allow_nan=False)},
        ]}
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if self.key_file is not None:
            try:
                key = _read_key(self.key_file)
                _validate_key(key, self.endpoint)
            except ModelError as error:
                raise ModelRequestRejected(str(error)) from None
            headers["Authorization"] = "Bearer " + key
        if request_key is not None:
            headers["Idempotency-Key"] = request_key
        limit = 2 * 1024 * 1024
        try:
            request = Request(self.endpoint, json.dumps(payload, ensure_ascii=False).encode("utf-8"), headers, method="POST")
            with build_opener(_NoRedirect()).open(request, timeout=60) as response:
                data = response.read(limit + 1)
        except HTTPError as error:
            error.close()
            if error.code in (401, 403):
                raise ModelRequestRejected(f"模型服务拒绝访问（HTTP {error.code}），请检查模型名称、密钥和访问权限。") from None
            raise ModelError(f"文本模型返回 HTTP {error.code}。请检查工作空间模型配置。") from None
        except (URLError, OSError, HTTPException, ValueError):
            raise ModelError("文本模型请求未返回。请检查端点连接。") from None
        if len(data) > limit:
            raise ModelResponseInvalid("文本模型响应超过大小限制。")
        try:
            message = json.loads(data)["choices"][0]["message"]["content"]
            if not isinstance(message, str):
                raise TypeError
        except (ValueError, KeyError, TypeError, IndexError, RecursionError):
            raise ModelResponseInvalid("模型响应缺少有效的文本内容。") from None
        if self.observe_reply is not None:
            self.observe_reply(payload["messages"], message)
        return message

    def invoke(self, *, prompt, args, request_key=None):
        """The parser receives raw model text and validates it as workflow source."""
        return self._complete(prompt, args, request_key)

    def invoke_record(self, *, prompt, args, output_type, types, request_key=None):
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
        raw = self._complete(prompt, args, request_key)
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


class WorkspaceModels:
    def __init__(self, store, secret_dir=None):
        self.store = store
        self.secret_dir = Path(secret_dir) if secret_dir is not None else Path("runtime/model-secrets")

    @staticmethod
    def _describe(workspace_id, row):
        return {
            "workspace_id": workspace_id,
            "configured": row is not None,
            "endpoint": row["endpoint"] if row else None,
            "model": row["model"] if row else None,
            "revision": row["revision"] if row else None,
            "implementation_id": "workspace-model:" + str(row["model_id"]) if row else None,
            "has_api_key": bool(row and row["key_id"]),
        }

    def describe(self, workspace_id):
        with self.store.transaction() as conn:
            return self._describe(workspace_id, self.store.text_model(conn, workspace_id))

    def configure(self, workspace_id, *, endpoint, model, api_key=None):
        if not isinstance(workspace_id, str) or not workspace_id.strip():
            raise ModelError("请选择工作空间。")
        endpoint, model = _connection(endpoint, model)
        _validate_key(api_key, endpoint)
        with self.store.transaction() as conn:
            self.store.lock_text_model(conn, workspace_id)
            old = self.store.text_model(conn, workspace_id)
            same_endpoint = old and old["endpoint"] == endpoint
            key_id = old["key_id"] if same_endpoint else None
            if api_key == "":
                key_id = None
            elif api_key:
                try:
                    saved = _read_key(self.secret_dir / str(key_id)) if key_id else ""
                except ModelError:
                    # A new credential restores the connection even if the old private file is lost.
                    saved = ""
                if not secrets.compare_digest(saved, api_key):
                    key_id = _write_key(self.secret_dir, api_key)
            if same_endpoint and old["model"] == model and old["key_id"] == key_id:
                return self._describe(workspace_id, old)
            row = self.store.add_text_model(conn, workspace_id, old["revision"] + 1 if old else 1,
                                            uuid4(), endpoint, model, key_id)
            return self._describe(workspace_id, row)

    def resolve(self, conn, workspace_id, implementation_id=None):
        model_id = None
        if implementation_id is not None:
            if not isinstance(implementation_id, str) or not implementation_id.startswith("workspace-model:"):
                return None
            try:
                model_id = UUID(implementation_id.removeprefix("workspace-model:"))
            except ValueError:
                return None
        row = self.store.text_model(conn, workspace_id, model_id)
        if row is None:
            return None
        key_file = self.secret_dir / str(row["key_id"]) if row["key_id"] else None
        return WorkspaceTextModel(row["endpoint"], row["model"], "workspace-model:" + str(row["model_id"]), key_file)

    def author(self, workspace_id):
        with self.store.transaction() as conn:
            return self.resolve(conn, workspace_id)
