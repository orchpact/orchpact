"""A real plugin wheel and isolated PostgreSQL, with only the HTTP provider substituted."""

from contextlib import contextmanager
from dataclasses import replace
from io import BytesIO
import json
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from orchpact.applications import Applications
from orchpact.canvas import CanvasAPI
from orchpact.compiler import CompileError, compile_workflow
from orchpact.executor import ExecutionError, Executor
from orchpact.flowfile_reader import parse
from orchpact.flowfile_writer import render
from orchpact.hosting import WorkspaceAccess
from orchpact.model_calls import authoring_binding, reconcile_model_result
from orchpact.plugins import PluginCatalog, PluginError, _contract
from orchpact.releases import Releases
from orchpact.store import PostgresStore
from orchpact.workspace_models import WorkspaceModels
from orchpact.workspace_plugins import WorkspacePlugins
from pg_cluster import isolated_postgres
from plugin_fixture import installed_plugin, legacy_policy_installed


SOURCE = """orchflow 1
app writer-app { entry = write@1 title = "撰写" }
type Draft { record = { body = NonemptyText } }
resource writer { kind = plugin interface = model.text.generate@1 effects = [plugin.model] usage = request }
prompt generate = "整理材料，保留原意"
flow write@1 {
  inputs = { material = NonemptyText }
  output = NonemptyText
  effects = { allow = [read.args, plugin.model] }
  entry = compose
  node compose {
    CALL writer(material = $in.material) prompt generate result { store = revision, type = Draft }
      -> end(body = $out.body)
  }
  node end(body = NonemptyText) { RETURN $body }
}
"""


class TextModelPluginTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store = PostgresStore(cls.enterClassContext(isolated_postgres()))
        cls.store.install()
        target = cls.enterClassContext(installed_plugin("text-model"))
        cls.catalog = PluginCatalog(paths=[target])

    def setUp(self):
        self.workspace = self._testMethodName
        self.identity = {"workspace_id": self.workspace, "actor_id": "author"}
        self.plugins = WorkspacePlugins(self.store, self.catalog)
        self.models = WorkspaceModels(self.store)
        self.engine = Executor(self.store, {}, plugins=self.plugins, models=self.models)
        self.source = parse(SOURCE)
        self.program = compile_workflow(self.source)
        self.model = self.models.configure(self.workspace, endpoint="http://127.0.0.1:9/v1/chat/completions", model="original")
        self.connection = self.model["implementation_id"]
        self.calls = []

    def bind(self):
        return self.plugins.bind(self.workspace, "writer", "text-model", definition=self.source,
                                 configuration={"connection": self.connection})

    @contextmanager
    def transport(self, reply):
        def send(request, *, timeout):
            message = json.loads(request.data)
            self.calls.append((message, request.get_header("Idempotency-key")))
            if isinstance(reply, Exception):
                raise reply
            response = {"choices": [{"message": {"content": reply}}]}
            return BytesIO(json.dumps(response).encode())
        with patch("orchpact.workspace_models.build_opener") as opener:
            opener.return_value.open.side_effect = send
            yield

    def run_trial(self, key="first"):
        return self.engine.start_trial(self.source, {"material": "测试材料"}, program_sha256=self.program["program_sha256"],
                                       **self.identity, request_key=key)

    def receipts(self):
        with self.store.transaction() as conn:
            return conn.execute("""
                SELECT c.call_id::text, c.owner_id, c.implementation_id, c.reserved_credits, c.completed, r.bindings
                FROM orchpact_model_calls c LEFT JOIN orchpact_runs r USING (run_id) WHERE c.workspace_id=%s
            """, (self.workspace,)).fetchall()

    def test_new_workflow_needs_no_quota_or_implicit_workspace_model(self):
        self.assertEqual(parse(render(self.source)), self.source)
        self.assertNotIn("budget", self.program)
        self.assertTrue(WorkspaceAccess(self.store, self.workspace).ready())
        with self.store.transaction() as conn:
            self.assertIsNone(conn.execute("SELECT to_regclass('orchpact_workspace_quotas') AS quota").fetchone()["quota"])
        self.assertIsNone(self.engine.authoring_model(self.source, self.workspace))
        with self.transport("未绑定时不应调用"):
            with self.assertRaises(ExecutionError) as error:
                self.run_trial()
            self.assertEqual(error.exception.code, "binding_unavailable")
        self.assertEqual(self.calls, [])
        self.assertEqual(self.receipts(), [])

    def test_new_host_rejects_handwritten_legacy_model_and_pinned_release_before_provider_call(self):
        from legacy_host import LegacyExecutor
        source = parse(SOURCE.replace("kind = plugin interface = model.text.generate@1", "kind = core.text")
                       .replace("plugin.model", "model.writer"))
        program = compile_workflow(source)
        apps = Applications(self.store, self.workspace, "author", None)
        apps.create({"id": "writer-app", "title": "空白"})
        models = WorkspaceModels(self.store, secret_dir=self.enterContext(TemporaryDirectory()))
        saved = models.configure(self.workspace, endpoint=self.model["endpoint"], model="credentialed",
                                 api_key="offline-fixture-only")
        self.assertTrue(saved["has_api_key"])
        engine = Executor(self.store, {}, models=models,
                          plugins=WorkspacePlugins(self.store, PluginCatalog(paths=[])))
        canvas = CanvasAPI(source, engine, **self.identity)
        # Model configuration exists and this historical release even has a genuine provider pin.
        historical = Releases(LegacyExecutor(self.store, {}, models=models))
        release = historical.publish(source, program["program_sha256"], workspace_id=self.workspace)
        with self.transport("不应调用"):
            self.assertIsNone(engine.authoring_model(source, self.workspace))
            for operation in (
                lambda: apps.import_file({"id": "copy", "document": render(source)}),
                lambda: apps.save("writer-app", {"revision": 1, "definition": source}),
                lambda: canvas.dispatch("POST", "/api/parse", {"description": "更新提示词", "definition": source}),
                lambda: canvas.dispatch("POST", "/api/compile", {"definition": source}),
                lambda: Releases(engine).publish(source, program["program_sha256"], workspace_id=self.workspace),
            ):
                with self.assertRaises(CompileError) as rejected:
                    operation()
                self.assertEqual(rejected.exception.diagnostic["source_path"], "resources.writer.kind")
            for operation in (
                lambda: engine.start(program, {"material": "材料"}, **self.identity, request_key="direct"),
                lambda: engine.start_published("writer-app", release["version"], {"material": "材料"},
                                               **self.identity, request_key="published"),
                lambda: engine.start_trial(source, {"material": "材料"}, **self.identity, request_key="trial",
                                           program_sha256=program["program_sha256"]),
            ):
                with self.assertRaises(ExecutionError) as rejected:
                    operation()
                self.assertEqual(rejected.exception.code, "binding_unavailable")
        self.assertEqual(self.calls, [])
        self.assertEqual(self.receipts(), [])
        self.assertEqual([a["id"] for a in apps.list()["applications"]], ["writer-app"])
        self.assertEqual(apps.draft("writer-app")["revision"], 1)
        self.bind()
        with self.transport("显式绑定已生效"):
            self.assertEqual(self.run_trial()["result"], "显式绑定已生效")

    def test_production_can_continue_only_the_exact_preexisting_legacy_run_and_provider_revision(self):
        from legacy_host import LegacyExecutor
        from test_human_instruction import WORKFLOW
        source = parse(WORKFLOW)
        historical = LegacyExecutor(self.store, {}, models=self.models)
        version = Releases(historical).publish(source, compile_workflow(source)["program_sha256"],
                                               workspace_id=self.workspace)["version"]
        release = ("intervention", version)
        with legacy_policy_installed(), self.transport("已整理"):
            wait = historical.start_published(*release, {"text": "旧实例"}, **self.identity, request_key="old")
            self.models.configure(self.workspace, endpoint=self.model["endpoint"], model="new")
            self.assertEqual(self.engine.start_published(*release, {"text": "旧实例"}, **self.identity, request_key="old"), wait)
            self.engine.submit(wait["run_id"], {"binding": wait["binding"], "kind": "send", "fields": {"material": "补件"}},
                               **self.identity, release=release, channel="form", request_key="supply")
            with self.assertRaises(ExecutionError) as denied:
                self.engine.start_published(*release, {"text": "旧实例"}, **self.identity, request_key="another")
            self.assertEqual(denied.exception.code, "binding_unavailable")
        self.assertEqual([message["model"] for message, _ in self.calls], ["original", "original"])
        self.assertTrue(all(row["implementation_id"] == self.connection for row in self.receipts()))

    def test_installation_connection_is_scoped_and_cannot_be_passed_as_runtime_port(self):
        with self.assertRaises(PluginError):
            self.plugins.bind("another-workspace", "writer", "text-model", configuration={"connection": self.connection})
        self.source["workflows"]["write@1"]["nodes"]["compose"]["CALL"]["args"]["connection"] = "$in.material"
        with self.assertRaises(CompileError) as error:
            compile_workflow(self.source)
        self.assertEqual(error.exception.diagnostic["field"], "CALL.args.connection")

    def test_unsupported_external_effects_refused_at_discovery(self):
        self.catalog.get("text-model")
        from orchpact_text_model import provide
        model = provide()
        self.assertEqual(_contract(model)["recovery"], "provider_receipt")
        for descriptor in (replace(model, recovery="replay_safe"), replace(model, recovery="fire_and_forget"),
                           replace(model, interface="api.payment@1", recovery="provider_receipt")):
            with self.subTest(descriptor=descriptor.interface, recovery=descriptor.recovery):
                with self.assertRaisesRegex(PluginError, "recovery"):
                    _contract(descriptor)

    def test_upgrade_keeps_original_metered_receipt_and_accepts_unmetered_plugin_receipt(self):
        from legacy_host import LegacyExecutor
        legacy_engine = LegacyExecutor(self.store, {}, plugins=self.plugins, models=self.models)
        old = parse(SOURCE)
        old["budget"] = {"scope": "instance_and_descendants", "payer": "instance.original_payer", "max_credits": 2}
        old["resources"]["writer"] = {"kind": "core.text", "effects": ["model.writer"], "usage": "request"}
        old["workflows"]["write@1"]["effects"]["allow"] = ["read.args", "model.writer"]
        with legacy_policy_installed(), self.transport("原始结果"):
            previous = legacy_engine.start(compile_workflow(old), {"material": "原始材料"}, **self.identity, request_key="legacy")
        original, = self.receipts()
        self.assertEqual(original["reserved_credits"], 1)
        # Previous releases generated an anonymous scope constraint. NOT VALID allows
        # this fixture to restore it even if another test has written an unmetered row.
        with self.store.transaction() as conn:
            conn.execute("ALTER TABLE orchpact_model_calls DROP CONSTRAINT orchpact_call_scope")
            conn.execute("""
                ALTER TABLE orchpact_model_calls ADD CHECK (
                    (purpose='author' AND run_id IS NULL AND reserved_credits IS NULL) OR
                    (purpose='runtime' AND run_id IS NOT NULL AND reserved_credits IS NOT NULL AND reserved_credits=1)
                ) NOT VALID
            """)
        self.store.install()
        self.assertEqual(self.receipts(), [original])
        self.bind()
        with self.transport("升级后"):
            self.assertEqual(self.run_trial()["result"], "升级后")
            self.assertEqual(self.engine.start(compile_workflow(old), {"material": "原始材料"}, **self.identity,
                                               request_key="legacy"), previous)
            with self.assertRaises(ExecutionError) as capped:
                legacy_engine.start(compile_workflow(old), {"material": "另一个受限调用"}, **self.identity, request_key="old-2")
            self.assertEqual(capped.exception.code, "legacy_policy_required")
        rows = self.receipts()
        self.assertCountEqual([row["reserved_credits"] for row in rows], [None, 1])
        self.assertEqual(len(self.calls), 2)

    def test_provider_is_pinned_for_runtime_and_authoring_and_trial_is_observable(self):
        grant = self.bind()
        from orchpact_text_model import generate
        observed = self.enterContext(patch("orchpact_text_model.generate", wraps=generate))
        self.models.configure(self.workspace, endpoint=self.model["endpoint"], model="updated")
        self.assertEqual(self.engine.authoring_model(self.source, self.workspace).connection.model, "original")
        with self.transport("已整理"):
            with self.assertRaises(ExecutionError) as missing:
                self.run_trial(None)
            self.assertEqual(missing.exception.code, "request_key_required")
            trial = self.run_trial()
            self.assertEqual(trial["result"], "已整理")
            self.assertEqual(self.run_trial(), trial)
            scope = dict(self.identity, app_id="writer-app")
            node, = self.engine.trial_nodes(trial["run_id"], **scope)["nodes"]
            trace, = self.engine.trial_trace(trial["run_id"], **scope, **node)["calls"]
        self.assertEqual(len(self.calls), 1)
        message, provider_key = self.calls[0]
        self.assertEqual(message["model"], "original")
        self.assertIn(self.source["prompts"]["generate"], message["messages"][0]["content"])
        self.assertEqual(trace["messages"], message["messages"])
        self.assertEqual(trace["inputs"], {"material": "测试材料"})
        self.assertEqual(trace["output"], {"body": "已整理"})
        receipt, = self.receipts()
        self.assertEqual(receipt["call_id"], provider_key)
        self.assertEqual(receipt["owner_id"], "author")
        self.assertIsNone(receipt["reserved_credits"])
        self.assertEqual(receipt["implementation_id"], grant["implementation_id"])
        self.assertEqual(observed.call_count, 1)
        context = observed.call_args.kwargs["context"]
        self.assertEqual((context.workspace_id, context.original_payer, context.run_id, context.call_id),
                         (self.workspace, "author", trial["run_id"], provider_key))
        self.assertFalse(any(value in json.dumps(message) for value in (self.workspace, "author", trial["run_id"],
                                                                         provider_key, "original_payer")))
        self.assertEqual(receipt["bindings"]["writer"], {"interface": "model.text.generate@1", "dispatch": "external",
                         "implementation_id": grant["implementation_id"], "connection": self.connection})
        with self.transport("工作流草稿"):
            provider = self.engine.authoring_model(self.source, self.workspace)
            author = authoring_binding(self.store, provider, **self.identity, request_key="parse")
            for _ in range(2):
                self.assertEqual(author.invoke(prompt="生成流程", args={"description": "按材料整理"}), "工作流草稿")
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.calls[1][0]["model"], "original")
        author_context = observed.call_args.kwargs["context"]
        self.assertIsNone(author_context.run_id)
        self.assertEqual((author_context.workspace_id, author_context.original_payer), (self.workspace, "author"))

    def test_unknown_outcome_requires_valid_reconciliation_before_retry(self):
        self.bind()
        with self.transport(OSError("响应丢失")):
            for _ in range(2):
                with self.assertRaises(ExecutionError) as blocked:
                    self.run_trial()
                self.assertEqual(blocked.exception.code, "model_outcome_unknown")
        row, = self.receipts()
        self.assertFalse(row["completed"])
        evidence = {"call_id": row["call_id"], "implementation_id": row["implementation_id"],
                    "provider_receipt": "checked-provider-operation"}
        for workspace, result, code in (("another-workspace", {"body": "已核实"}, "not_found"),
                                        (self.workspace, {"unexpected": "未知"}, None)):
            with self.assertRaises(ExecutionError) as rejected:
                reconcile_model_result(self.store, workspace_id=workspace, result=result, **evidence)
            if code:
                self.assertEqual(rejected.exception.code, code)
        reconcile_model_result(self.store, workspace_id=self.workspace, result={"body": "已核实"}, **evidence)
        self.engine = Executor(self.store, {}, plugins=WorkspacePlugins(self.store, self.catalog))
        with self.transport(OSError("不应再次请求")):
            self.assertEqual(self.run_trial()["result"], "已核实")
        self.assertEqual(len(self.calls), 1)

    def test_reviewer_continuation_uses_run_owner_in_trusted_plugin_context(self):
        from test_human_instruction import WORKFLOW

        source = parse(WORKFLOW.replace("model.writer", "plugin.model"))
        del source["budget"]
        source["resources"]["writer"] = self.source["resources"]["writer"]
        source["workflows"]["main@1"]["nodes"]["decide"]["cases"]["send_back"] = {"to": "write", "args": {}}
        self.bind()
        from orchpact_text_model import generate
        observer = self.enterContext(patch("orchpact_text_model.generate", wraps=generate))
        published = Releases(self.engine).publish(source, compile_workflow(source)["program_sha256"], workspace_id=self.workspace)
        release = ("intervention", published["version"])
        owner, reviewer = "customer-account", "reviewer-account"
        self.store.grant_role(self.workspace, reviewer, "operations")
        with self.transport("生成内容"):
            opened = self.engine.start_published(*release, {"text": "原始材料"}, workspace_id=self.workspace, actor_id=owner,
                                                  request_key="start")
            scope = {"workspace_id": self.workspace, "release": release}
            run = opened["run_id"]
            self.engine.submit(run, {"binding": opened["binding"], "kind": "send", "fields": {"material": "新材料"}},
                               **scope, actor_id=owner, channel="form", request_key="supply")
            review = self.engine.get(run, actor_id=reviewer, **scope)
            self.engine.submit(run, {"binding": review["binding"], "kind": "send_back", "fields": {"note": "修订"}},
                               **scope, actor_id=reviewer, channel="form", request_key="return")
        self.assertEqual(observer.call_count, 3)
        for invocation, (message, key) in zip(observer.call_args_list, self.calls, strict=True):
            context = invocation.kwargs["context"]
            self.assertEqual((context.workspace_id, context.original_payer, context.run_id, context.call_id),
                             (self.workspace, owner, run, key))
            self.assertFalse(any(value in json.dumps(message) for value in (self.workspace, owner, reviewer, key, run)))
