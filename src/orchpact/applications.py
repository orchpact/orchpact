"""Author-owned blank applications and editable sources, separate from release snapshots."""

import re

from psycopg.types.json import Jsonb
from psycopg.errors import UntranslatableCharacter

from .app_http import RequestError, fields
from .compiler import compile_workflow
from .flowfile_reader import MAX_BYTES, FlowSyntaxError, parse
from .schema import IDENT, NAME, PINNED, require_plugin_models, validate


def core_resources():
    return {"writer": {"kind": "core.text", "effects": ["model.writer"], "usage": "tokens"}}


def _text(value, limit):
    return (isinstance(value, str) and 0 < len(value) <= limit and value.strip()
            and not re.search(r"[\x00-\x1f\ud800-\udfff]", value))


def _blank_definition(payload):
    fields(payload, ("id", "title"), ("input_name", "input_label"))
    app, title = payload["id"], payload["title"]
    name, label = payload.get("input_name", "text"), payload.get("input_label", "输入文本")
    if not (_text(app, 96) and re.fullmatch(NAME, app) and _text(title, 160)
            and _text(name, 96) and re.fullmatch(IDENT, name) and _text(label, 160)):
        raise RequestError(400, "请填写应用名称、有效的应用和输入标识以及输入标签。")
    return {
        "format": "orchpact.v1",
        "application": {"id": app, "entry": "main@1", "title": title, "input_labels": {name: label}},
        "resources": {}, "types": {}, "prompts": {},
        "workflows": {"main@1": {"inputs": {name: "NonemptyText"}, "output": "NonemptyText",
                                 "effects": {"allow": ["read.args"]}, "entry": "", "nodes": {}}},
    }


class Applications:
    def __init__(self, store, workspace_id, actor_id, builtin, *, validate_models=require_plugin_models):
        self.store, self.workspace, self.actor, self.builtin = store, workspace_id, actor_id, builtin
        self.validate_models = validate_models

    def list(self):
        with self.store.transaction() as conn:
            rows = conn.execute("""
                SELECT app_id AS id, definition->'application'->>'title' AS title
                FROM orchpact_application_drafts WHERE workspace_id=%s AND owner_id=%s ORDER BY app_id
            """, (self.workspace, self.actor)).fetchall()
        apps = [{**row, "builtin": False} for row in rows]
        if self.builtin is not None:
            apps.insert(0, {"id": self.builtin, "title": self.builtin, "builtin": True})
        return {"applications": apps}

    def create(self, payload):
        return self._insert(_blank_definition(payload))

    def import_file(self, payload):
        fields(payload, ("id", "document"), ("title",))
        app, document = payload["id"], payload["document"]
        if not _text(app, 96) or not re.fullmatch(NAME, app):
            raise RequestError(400, "请填写有效的新应用标识。")
        if not isinstance(document, str):
            raise RequestError(400, "请选择 UTF-8 编码的 .orchflow 文件。")
        try:
            if len(document) > MAX_BYTES or len(document.encode("utf-8")) > MAX_BYTES:
                raise RequestError(413, ".orchflow 文件超过 2 MiB。")
            definition = parse(document)
        except UnicodeError as error:
            raise RequestError(422, ".orchflow 文件包含无效的 Unicode 字符。") from error
        except FlowSyntaxError as error:
            raise RequestError(422, f".orchflow 语法错误（第 {error.line} 行，第 {error.column} 列）：{error}") from error

        # Validate the file's declared identity before assigning the copy a local identity.
        from .workflow_libraries import WorkflowLibraries
        definition = WorkflowLibraries(self.store, self.workspace).link(definition)
        validate(definition)
        self.validate_models(definition)
        header = definition["application"]
        title = payload.get("title", header.get("title", header["id"]))
        if not _text(title, 160):
            raise RequestError(400, "请为导入的应用填写有效名称（最多 160 字）。")
        header.update(id=app, title=title)
        compile_workflow(definition)
        try:
            return self._insert(definition)
        except UntranslatableCharacter as error:
            raise RequestError(422, "文件中的文字包含工作空间无法存储的字符。") from error

    def _insert(self, definition):
        app = definition["application"]["id"]
        if app == self.builtin:
            raise RequestError(409, "应用标识已被占用。")
        with self.store.transaction() as conn:
            inserted = conn.execute("""
                INSERT INTO orchpact_application_drafts(workspace_id, owner_id, app_id, definition)
                VALUES (%s,%s,%s,%s) ON CONFLICT (workspace_id,app_id) DO NOTHING RETURNING revision
            """, (self.workspace, self.actor, app, Jsonb(definition))).fetchone()
        if inserted is None:
            raise RequestError(409, "应用标识已被占用。")
        return {"id": app, "title": definition["application"]["title"], **inserted, "definition": definition}

    def draft(self, app):
        with self.store.transaction() as conn:
            row = conn.execute("""
                SELECT definition, revision FROM orchpact_application_drafts
                WHERE workspace_id=%s AND owner_id=%s AND app_id=%s
            """, (self.workspace, self.actor, app)).fetchone()
        if row is None:
            raise RequestError(404, "未找到此应用。")
        return row

    def save(self, app, payload):
        fields(payload, ("definition", "revision"))
        definition, revision = payload["definition"], payload["revision"]
        if type(revision) is not int or not 1 <= revision < 2**63:
            raise RequestError(400, "需要有效的草稿版本。")
        header = definition.get("application") if isinstance(definition, dict) else None
        if not isinstance(header, dict) or header.get("id") != app:
            raise RequestError(400, "草稿必须属于当前应用。")
        entry = header.get("entry")
        if (not _text(header.get("title"), 160) or not isinstance(entry, str) or not re.fullmatch(PINNED, entry)
                or not all(isinstance(definition.get(key), dict) for key in ("types", "resources", "prompts", "workflows"))
                or not isinstance(definition["workflows"].get(entry), dict)):
            raise RequestError(400, "草稿缺少应用名称、入口或工作流声明。")
        # Incomplete wiring is valid to save; compilation remains mandatory for starting a trial.
        self.validate_models(definition)
        with self.store.transaction() as conn:
            row = conn.execute("""
                UPDATE orchpact_application_drafts SET definition=%s, revision=revision+1
                WHERE workspace_id=%s AND owner_id=%s AND app_id=%s AND revision=%s RETURNING revision
            """, (Jsonb(definition), self.workspace, self.actor, app, revision)).fetchone()
        if row is None:
            raise RequestError(409, "草稿已在其他窗口修改，请重新载入后再保存。")
        return row
