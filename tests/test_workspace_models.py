"""Versioned workspace connections, private credentials and the two text model call contracts."""

from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from uuid import uuid4

import psycopg
from orchpact.store import PostgresStore
from orchpact.workspace_models import ModelError, ModelRequestRejected, ModelResponseInvalid, WorkspaceModels, WorkspaceTextModel
from pg_cluster import isolated_postgres


URL = "https://model.invalid/v1/chat/completions"
KEY = "test-only-bearer"


def model_response(text):
    return BytesIO(json.dumps({"choices": [{"message": {"content": text}}]}).encode())


class RecordGenerationTests(unittest.TestCase):
    def setUp(self):
        self.model = WorkspaceTextModel(URL, "offline", "offline@1", None)

    def generate(self, content, fields):
        opener = Mock()
        opener.open.return_value = model_response(content)
        with patch("orchpact.workspace_models.build_opener", return_value=opener):
            record = self.model.invoke_record(prompt="写作", args={"material": "参考材料中的格式示例"},
                                              output_type="Section", types={"Section": {"record": fields}})
        opener.open.assert_called_once()
        envelope = json.loads(opener.open.call_args.args[0].data)
        self.assertEqual(set(envelope), {"model", "messages"})
        self.assertNotIn("参考材料中的格式示例", envelope["messages"][0]["content"])
        return record

    def test_single_text_port_accepts_multiline_body_verbatim_or_exact_json(self):
        body = "  第一节：背景\n第二节：进展\n"
        for kind in ("Text", "NonemptyText"):
            self.assertEqual(self.generate(body, {"summary": kind}), {"summary": body})
            self.assertEqual(self.generate(json.dumps({"summary": body}), {"summary": kind}), {"summary": body})

    def test_malformed_structured_result_cannot_turn_into_the_text_of_a_field(self):
        for invalid in ('{"points":', '["one", "two"]', '```json\n{"x": "1"}\n```', '~~~\n[1]\n~~~'):
            with self.subTest(invalid=invalid), self.assertRaises(ModelResponseInvalid):
                self.generate(invalid, {"points": "NonemptyText"})
        # The interpreter sees the actual keys and will reject this, even for a one-field record.
        self.assertEqual(self.generate('{"invented":"one"}', {"points": "Text"}), {"invented": "one"})
        with self.assertRaises(ModelResponseInvalid):
            self.generate("无字段的正文", {"title": "Text", "body": "Text"})


class WorkspaceModelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store = PostgresStore(cls.enterClassContext(isolated_postgres()))
        cls.store.install()

    def setUp(self):
        self.workspace = "workspace-" + uuid4().hex
        self.directory = Path(self.enterContext(TemporaryDirectory())) / "secrets"
        self.models = WorkspaceModels(self.store, self.directory)

    def save(self, model="model-a", **options):
        return self.models.configure(self.workspace, endpoint=URL, model=model, **options)

    def test_immutable_separate_workspaces_and_write_only_credential(self):
        self.assertFalse(self.models.describe(self.workspace)["configured"])
        self.assertIsNone(self.models.author(self.workspace))
        first = self.save(api_key=KEY)
        self.assertTrue(first["has_api_key"])
        self.assertNotIn(KEY, json.dumps(first))
        self.assertEqual(first, self.save(api_key=KEY))
        self.assertEqual(first, self.save())
        self.assertEqual(first["revision"], 1)
        self.assertEqual(self.directory.stat().st_mode & 0o777, 0o700)
        key_file, = self.directory.iterdir()
        self.assertEqual(key_file.stat().st_mode & 0o777, 0o600)
        self.assertEqual(key_file.read_text(), KEY)
        rotated = self.save(api_key="another-test-bearer")
        self.assertEqual(rotated["revision"], 2)
        self.assertNotEqual(rotated["implementation_id"], first["implementation_id"])
        other = self.workspace + "-other"
        rerouted = self.models.configure(self.workspace, endpoint="https://new.invalid/v1/chat/completions", model="new")
        self.assertFalse(rerouted["has_api_key"])
        self.assertFalse(self.models.describe(other)["configured"])
        restarted = WorkspaceModels(self.store, self.directory)
        with self.store.transaction() as conn:
            original = restarted.resolve(conn, self.workspace, first["implementation_id"])
            self.assertIsNone(restarted.resolve(conn, other, first["implementation_id"]))
            self.assertIsNone(restarted.resolve(conn, self.workspace, "unknown"))
            rows = conn.execute("SELECT row_to_json(m)::text AS persisted FROM orchpact_text_models m "
                                "WHERE workspace_id = %s", (self.workspace,)).fetchall()
        self.assertNotIn(KEY, str(rows))
        self.assertNotIn("another-test-bearer", str(rows))
        self.assertEqual(original.model, "model-a")
        self.assertEqual(original.key_file.read_text(), KEY)
        for sql in ("UPDATE orchpact_text_models SET model='x' WHERE workspace_id=%s",
                    "DELETE FROM orchpact_text_models WHERE workspace_id=%s"):
            with self.subTest(sql=sql), self.assertRaises(psycopg.Error), self.store.transaction() as conn:
                conn.execute(sql, (self.workspace,))

    def test_parallel_equivalent_saves_allocate_one_revision(self):
        with ThreadPoolExecutor(max_workers=3) as workers:
            results = list(workers.map(lambda _: self.save(api_key=KEY), range(3)))
        self.assertEqual([r["revision"] for r in results], [1, 1, 1])
        self.assertEqual(len(list(self.directory.iterdir())), 1)

    def test_shared_host_without_private_directory_can_use_only_keyless_connections(self):
        model = WorkspaceModels(self.store, local_secrets=False)
        model.configure(self.workspace, endpoint=URL, model="local")
        self.assertIsNotNone(model.author(self.workspace))
        with self.assertRaisesRegex(ModelError, "ORCHPACT_MODEL_SECRET_DIR"):
            model.configure(self.workspace, endpoint=URL, model="local", api_key=KEY)
        self.save(api_key=KEY)
        self.assertIsNone(model.author(self.workspace))

    def test_key_can_be_cleared_and_config_errors_never_echo_secrets(self):
        self.save(api_key=KEY)
        changed_name = self.save("new-name")
        self.assertTrue(changed_name["has_api_key"])
        cleared = self.save("new-name", api_key="")
        self.assertFalse(cleared["has_api_key"])
        for bad in ("http://remote.invalid/v1/chat/completions", "https://name:" + KEY + "@remote.invalid/",
                    "https://remote.invalid/?key=" + KEY):
            with self.subTest(endpoint=bad), self.assertRaises(ModelError) as raised:
                self.models.configure(self.workspace, endpoint=bad, model="new", api_key=KEY)
            self.assertNotIn(KEY, str(raised.exception))
        self.assertEqual(cleared, self.models.describe(self.workspace))

    def test_author_and_runtime_use_same_connection_and_scope_output_contract(self):
        saved = self.save(api_key=KEY)
        author = self.models.author(self.workspace)
        with self.store.transaction() as conn:
            runtime = self.models.resolve(conn, self.workspace, saved["implementation_id"])
        self.assertEqual(author, runtime)
        opener = Mock()
        opener.open.side_effect = [model_response('{"format":"orchpact.v1"}'),
                                   model_response('{"body":{"summary":"one point"}}')]
        with patch("orchpact.workspace_models.build_opener", return_value=opener):
            context = {"description": "先列提纲"}
            text = author.invoke(prompt="return source", args=context, request_key="author-request")
            self.assertEqual(json.loads(text)["format"], "orchpact.v1")
            types = {"Outline": {"record": {"body": "Paragraph"}}, "Paragraph": {"record": {"summary": "Text"}},
                     "Other": {"record": {"private_field": "Text"}}}
            record = runtime.invoke_record(prompt="按提纲写报告", args={"outline": "已经生成的大纲"},
                                           output_type="Outline", types=types, request_key="run-call")
            self.assertEqual(record, {"body": {"summary": "one point"}})
        calls = opener.open.call_args_list
        for call, key in zip(calls, ("author-request", "run-call")):
            req = call.args[0]
            self.assertEqual(req.full_url, URL)
            self.assertEqual(req.get_header("Authorization"), "Bearer " + KEY)
            self.assertEqual(req.get_header("Idempotency-key"), key)
            self.assertEqual(json.loads(req.data)["model"], "model-a")
            self.assertNotIn(KEY.encode(), req.data)
            self.assertGreater(call.kwargs["timeout"], 0)
        envelope = json.loads(calls[1].args[0].data)
        system, user = envelope["messages"]
        details = json.loads(system["content"].rsplit("\n宿主输出契约\n", 1)[1].splitlines()[0])
        self.assertEqual(json.loads(system["content"].splitlines()[-1]), {"body": {"summary": "按任务填写文本"}})
        self.assertNotIn("response_format", envelope)
        self.assertEqual(details["output_type"], "Outline")
        self.assertEqual(sorted(details["types"]), ["Outline", "Paragraph"])
        self.assertEqual(json.loads(user["content"]), {"outline": "已经生成的大纲"})

    def test_missing_key_and_auth_refusal_are_definitive(self):
        self.save(api_key=KEY)
        endpoint = self.models.author(self.workspace)
        opener = Mock()
        with patch("orchpact.workspace_models.build_opener", return_value=opener):
            for status in (401, 403):
                opener.open.side_effect = HTTPError(URL, status, "refused", {}, BytesIO(b"private provider response"))
                with self.assertRaisesRegex(ModelRequestRejected, str(status)):
                    endpoint.invoke(prompt="写报告", args={})
            endpoint.key_file.unlink()
            with self.assertRaisesRegex(ModelRequestRejected, "密钥"):
                endpoint.invoke(prompt="写报告", args={})
        self.assertEqual(opener.open.call_count, 2)

    def test_runtime_record_rejects_ambiguous_or_non_json_content(self):
        self.save()
        endpoint = self.models.author(self.workspace)
        for raw in ('{"body":"first","body":"second"}', '{"body":NaN}', '["not a record"]'):
            with self.subTest(raw=raw):
                opener = Mock()
                opener.open.return_value = model_response(raw)
                with patch("orchpact.workspace_models.build_opener", return_value=opener), self.assertRaises(ModelResponseInvalid):
                    endpoint.invoke_record(prompt="写作", args={}, output_type="Draft", types={"Draft": {"record": {"body": "Text"}}})

    def test_provider_failures_are_sanitized_and_not_retried(self):
        self.save(api_key=KEY)
        endpoint = self.models.author(self.workspace)
        opener = Mock()
        opener.open.side_effect = HTTPError(URL, 429, "private-provider-response", None, BytesIO())
        with patch("orchpact.workspace_models.build_opener", return_value=opener), self.assertRaisesRegex(ModelError, "HTTP 429") as failure:
            endpoint.invoke(prompt="return JSON", args={})
        self.assertNotIn("private-provider-response", str(failure.exception))
        self.assertNotIn(KEY, str(failure.exception))
        opener.open.assert_called_once()
