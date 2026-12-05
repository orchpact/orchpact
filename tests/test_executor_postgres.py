"""Report assistant acceptance against a disposable PostgreSQL cluster."""

from base64 import b64decode
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from uuid import uuid4
from xml.etree import ElementTree
from zipfile import ZipFile

import psycopg
from psycopg.conninfo import make_conninfo

from orchpact.bindings import OfflineBinding
from orchpact.compiler import compile_workflow
from orchpact.executor import ExecutionError
from legacy_host import LegacyExecutor as Executor
from orchpact.plugins import PluginCatalog
from orchpact.store import PostgresStore
from orchpact.workspace_plugins import WorkspacePlugins
from pg_cluster import isolated_postgres
from plugin_fixture import installed_word


EXAMPLE = Path(__file__).resolve().parents[1] / "tests/fixtures/workflows" / "report-assistant"
sys.path.insert(0, str(EXAMPLE))
try:
    from offline_bindings import offline_bindings
finally:
    sys.path.pop(0)

OWNER = {"workspace_id": "team-A", "actor_id": "alice"}
INPUTS = {"topic": "研发进展", "material": "交付日期提前，附录含测试结果。"}
DOCX_MEDIA = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def action(preview, kind="confirm", **fields):
    return {"kind": kind, "binding": dict(preview["binding"]), "fields": fields}


def submit(executor, preview, kind, key, **fields):
    channel = "explicit_confirmation" if kind == "confirm" else "form"
    return executor.submit(preview["run_id"], action(preview, kind, **fields),
                           channel=channel, request_key=key, **OWNER)


def paragraphs(file):
    with ZipFile(BytesIO(b64decode(file["data"], validate=True))) as document:
        root = ElementTree.fromstring(document.read("word/document.xml"))
    w = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    return ["".join(node.text or "" for node in para.iter(w + "t")) for para in root.iter(w + "p")]


class PostgresReportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dsn = cls.enterClassContext(isolated_postgres())
        cls.store = PostgresStore(cls.dsn)
        cls.store.install()
        cls.word_target = cls.enterClassContext(installed_word())
        # Only serialized compiler output crosses the executor boundary.
        example = json.loads((EXAMPLE / "workflow.json").read_text(encoding="utf-8"))
        cls.program = json.loads(json.dumps(compile_workflow(example)))

    def setUp(self):
        self.bindings = offline_bindings()
        self.plugins = WorkspacePlugins(self.store, PluginCatalog(paths=[self.word_target]))
        self.plugins.bind(OWNER["workspace_id"], "word", "word-export")
        self.engine = Executor(self.store, self.bindings, plugins=self.plugins)

    def start(self, fmt="docx", executor=None):
        return (executor or self.engine).start(self.program, {**INPUTS, "format": fmt}, **OWNER)

    def counts(self, run_id):
        with self.store.transaction() as conn:
            return conn.execute("""
                SELECT (SELECT count(*) FROM orchpact_waits WHERE run_id=%s) AS waits,
                       (SELECT count(*) FROM orchpact_waits WHERE run_id=%s AND NOT closed) AS open_waits,
                       (SELECT count(*) FROM orchpact_acceptances WHERE run_id=%s) AS acceptances,
                       (SELECT count(*) FROM orchpact_receipts WHERE run_id=%s) AS receipts
                """, (run_id,) * 4).fetchone()

    def assertCounts(self, preview, *, waits, open_waits, acceptances, receipts):
        self.assertEqual(self.counts(preview["run_id"]), {
            "waits": waits, "open_waits": open_waits, "acceptances": acceptances, "receipts": receipts,
        })

    def test_report_previews_revisions_and_delivers_exact_bytes_in_each_format(self):
        for fmt in ("text", "docx"):
            with self.subTest(fmt=fmt):
                initial = self.start(fmt)
                self.assertEqual(initial["status"], "waiting")
                revised = submit(self.engine, initial, "revise", "revise-1", note="列出潜在风险")
                self.assertEqual(revised["status"], "waiting")
                before = initial["candidate"]["source"]
                after = revised["candidate"]["source"]
                self.assertEqual(after["derived_from"], before["revision_id"])
                self.assertNotEqual(initial["binding"]["candidate_id"], revised["binding"]["candidate_id"])
                self.assertIn("列出潜在风险", after["value"]["body"])
                self.assertNotEqual(before["value"]["title"], after["value"]["title"])
                for response in (initial, revised):
                    candidate = response["candidate"]
                    self.assertEqual(candidate["tag"], fmt)
                    draft, payload = candidate["source"]["value"], candidate["payload"]
                    if fmt == "docx":
                        self.assertEqual(payload["media_type"], DOCX_MEDIA)
                        text = paragraphs(payload)
                        self.assertEqual(text[0], draft["title"])
                        self.assertEqual("\n".join(text[1:]), draft["body"])
                        content = b64decode(payload["data"], validate=True)
                    else:
                        self.assertEqual(payload, draft["body"])
                        content = payload.encode("utf-8")
                    self.assertEqual(sha256(content).hexdigest(), response["binding"]["payload_sha256"])
                delivery = submit(self.engine, revised, "confirm", "confirm-2")
                self.assertEqual(delivery["status"], "completed")
                self.assertEqual(delivery["binding"], revised["binding"])
                self.assertEqual(delivery["candidate"], revised["candidate"])
                self.assertCounts(delivery, waits=2, open_waits=0, acceptances=1, receipts=2)

    def test_preflight_requires_word_only_for_word_reports(self):
        self.plugins.unbind(OWNER["workspace_id"], "word")
        calls = []
        writer = self.bindings["writer"]
        def record(*, prompt, args):
            calls.append(args)
            return writer.invoke(prompt=prompt, args=args)
        engine = Executor(self.store, {"writer": OfflineBinding(writer.interface, writer.implementation_id, record)},
                          plugins=self.plugins)
        with self.assertRaises(ExecutionError) as rejected:
            self.start("docx", engine)
        self.assertEqual(rejected.exception.code, "binding_unavailable")
        self.assertEqual(calls, [])
        self.assertEqual(self.start("text", engine)["candidate"]["tag"], "text")
        self.assertEqual(len(calls), 1)

    def test_restart_cannot_substitute_a_different_renderer_but_can_confirm_saved_bytes(self):
        preview = self.start()
        new_target = self.enterContext(installed_word(version="2.0.0"))
        store = PostgresStore(self.dsn)
        upgraded = WorkspacePlugins(store, PluginCatalog(paths=[new_target]))
        upgraded.bind(OWNER["workspace_id"], "word", "word-export")
        restarted = Executor(store, self.bindings, plugins=upgraded)
        with self.assertRaises(ExecutionError):
            submit(restarted, preview, "revise", "amend", note="解释差异")
        self.assertEqual(restarted.get(preview["run_id"], **OWNER), preview)
        self.assertCounts(preview, waits=1, open_waits=1, acceptances=0, receipts=0)
        disconnected = Executor(store, {}, plugins=WorkspacePlugins(store, PluginCatalog(paths=[])))
        final = submit(disconnected, preview, "confirm", "ok")
        self.assertEqual(final["candidate"]["payload"], preview["candidate"]["payload"])

    def test_old_wait_cannot_confirm_even_if_both_revisions_have_identical_bytes(self):
        def same_draft(*, prompt, args):
            return {"title": "相同标题", "body": "相同正文"}
        writer = self.bindings["writer"]
        engine = Executor(self.store, {"writer": OfflineBinding(writer.interface, "fixture.same@1", same_draft)},
                          plugins=self.plugins)
        old = self.start("text", engine)
        current = submit(engine, old, "revise", "r", note="再看一遍")
        self.assertEqual(old["binding"]["payload_sha256"], current["binding"]["payload_sha256"])
        self.assertNotEqual(old["binding"]["source_revision"], current["binding"]["source_revision"])
        with self.assertRaises(ExecutionError) as failure:
            submit(engine, old, "confirm", "late")
        self.assertEqual(failure.exception.code, "stale_binding")
        self.assertEqual(engine.get(old["run_id"], **OWNER), current)
        self.assertCounts(current, waits=2, open_waits=1, acceptances=0, receipts=1)

    def test_retries_recover_original_responses_without_invoking_adapters_again(self):
        calls = []
        original_invoke = OfflineBinding.invoke
        def record(binding, **request):
            calls.append(binding.interface)
            return original_invoke(binding, **request)
        self.enterContext(patch.object(OfflineBinding, "invoke", record))
        engine = self.engine
        original = self.start("docx", engine)
        revised = submit(engine, original, "revise", "revise-1", note="重写结尾")
        confirmed = submit(engine, revised, "confirm", "confirm-2")
        self.assertEqual(calls, ["core.text", "document.word.render@1"] * 2)
        # Discard both original responses, as a client with a lost connection would.
        store = PostgresStore(self.dsn)
        restarted = Executor(store, self.bindings, plugins=WorkspacePlugins(store, PluginCatalog(paths=[self.word_target])))
        self.assertEqual(submit(restarted, original, "revise", "revise-1", note="重写结尾"), revised)
        self.assertEqual(submit(restarted, revised, "confirm", "confirm-2"), confirmed)
        with self.assertRaises(ExecutionError):
            submit(restarted, original, "revise", "revise-1", note="改为删除附录")
        self.assertEqual(calls, ["core.text", "document.word.render@1"] * 2)
        self.assertCounts(confirmed, waits=2, open_waits=0, acceptances=1, receipts=2)

    def test_fresh_process_resumes_saved_wait_without_workflow_source_or_program_argument(self):
        first = self.start()
        run_id = first["run_id"]
        code = """
import json, sys
from orchpact.executor import Executor
from orchpact.store import PostgresStore
data = json.load(sys.stdin)
sys.path.insert(0, data['fixtures'])
from offline_bindings import offline_bindings
from orchpact.plugins import PluginCatalog
sys.path.insert(0, data['word_target'])
from orchpact.workspace_plugins import WorkspacePlugins
store = PostgresStore(data['dsn'])
runner = Executor(store, offline_bindings(), plugins=WorkspacePlugins(store, PluginCatalog(paths=[data['word_target']])))
who = data['who']
preview = runner.get(data['run_id'], **who)
request = {'kind':'revise', 'binding':preview['binding'], 'fields':{'note':'换用重启后的说明'}}
revised = runner.submit(data['run_id'], request, **who, channel='form', request_key='after-restart')
print(json.dumps([preview, revised]))
"""
        context = {"fixtures": str(EXAMPLE), "word_target": self.word_target,
                   "dsn": self.dsn, "who": OWNER, "run_id": run_id}
        with tempfile.TemporaryDirectory() as empty_workdir:
            process = subprocess.run([sys.executable, "-B", "-c", code], input=json.dumps(context),
                                     text=True, capture_output=True, cwd=empty_workdir, timeout=20)
        self.assertEqual(process.returncode, 0, process.stderr)
        restored, revised = json.loads(process.stdout)
        self.assertEqual(restored, first)
        self.assertEqual(self.engine.get(run_id, **OWNER), revised)
        self.assertIn("换用重启后的说明", revised["candidate"]["source"]["value"]["body"])
        self.assertEqual(submit(self.engine, revised, "confirm", "finish")["candidate"], revised["candidate"])

    def test_workspace_and_owner_are_checked_before_returning_a_receipt(self):
        initial = self.start("text")
        delivery = submit(self.engine, initial, "confirm", "known-key")
        for wrong in (dict(OWNER, actor_id="mallory"), dict(OWNER, workspace_id="team-B")):
            with self.subTest(wrong=wrong):
                with self.assertRaises(ExecutionError):
                    self.engine.get(initial["run_id"], **wrong)
                with self.assertRaises(ExecutionError):
                    self.engine.submit(initial["run_id"], action(initial), **wrong,
                                       channel="explicit_confirmation", request_key="known-key")
        self.assertEqual(self.engine.get(initial["run_id"], **OWNER), delivery)

    def test_rollback_between_writes_and_response_leaves_original_wait_open(self):
        first = self.start()
        put = self.store.put_receipt
        def fail_after_insert(*args, **kwargs):
            put(*args, **kwargs)
            raise RuntimeError("simulated process loss before COMMIT")
        with patch.object(self.store, "put_receipt", side_effect=fail_after_insert):
            with self.assertRaisesRegex(RuntimeError, "before COMMIT"):
                submit(self.engine, first, "confirm", "k")
        self.assertEqual(self.engine.get(first["run_id"], **OWNER), first)
        self.assertCounts(first, waits=1, open_waits=1, acceptances=0, receipts=0)
        self.assertEqual(submit(self.engine, first, "confirm", "k")["status"], "completed")
        self.assertCounts(first, waits=1, open_waits=0, acceptances=1, receipts=1)

    def test_racing_submissions_block_and_only_one_changes_the_wait(self):
        for duplicate in (False, True):
            with self.subTest(same_request=duplicate):
                first = self.start("text")
                b_name = f"orchpact-racer-{uuid4().hex}"
                store_b = PostgresStore(make_conninfo(self.dsn, application_name=b_name))
                engine_b = Executor(store_b, self.bindings,
                                    plugins=WorkspacePlugins(store_b, PluginCatalog(paths=[self.word_target])))
                holding = threading.Event()
                release = threading.Event()
                backend = []
                close = self.store.close_wait
                def hold_after_close(conn, *args, **kwargs):
                    result = close(conn, *args, **kwargs)
                    backend.append(conn.info.backend_pid)
                    holding.set()
                    if not release.wait(12):
                        raise RuntimeError("test did not release the winning transaction")
                    return result

                with patch.object(self.store, "close_wait", side_effect=hold_after_close):
                    with ThreadPoolExecutor(max_workers=2) as pool:
                        kind, fields = ("confirm", {}) if duplicate else ("revise", {"note": "补充时间表"})
                        winner = pool.submit(submit, self.engine, first, kind, "A", **fields)
                        try:
                            self.assertTrue(holding.wait(5), "session A did not consume the wait")
                            loser = pool.submit(submit, engine_b, first, "confirm", "A" if duplicate else "B")
                            deadline = time.monotonic() + 5
                            with psycopg.connect(self.dsn, autocommit=True) as observer:
                                while time.monotonic() < deadline:
                                    blocked = observer.execute("""
                                        SELECT EXISTS (SELECT FROM pg_stat_activity
                                            WHERE application_name=%s AND wait_event_type='Lock'
                                            AND %s = ANY(pg_blocking_pids(pid)))
                                        """, (b_name, backend[0])).fetchone()[0]
                                    if blocked:
                                        break
                                    time.sleep(0.015)
                                else:
                                    self.fail("PostgreSQL never observed B waiting for A's lock")
                        finally:
                            release.set()
                        result = winner.result(timeout=5)
                        if duplicate:
                            self.assertEqual(loser.result(timeout=5), result)
                            self.assertCounts(first, waits=1, open_waits=0, acceptances=1, receipts=1)
                        else:
                            with self.assertRaises(ExecutionError) as failure:
                                loser.result(timeout=5)
                            self.assertEqual(failure.exception.code, "stale_binding")
                            self.assertEqual(self.engine.get(first["run_id"], **OWNER), result)
                            self.assertCounts(first, waits=2, open_waits=1, acceptances=0, receipts=1)

    def test_database_preserves_snapshots_consumed_previews_and_receipts(self):
        preview = self.start("text")
        final = submit(self.engine, preview, "confirm", "confirm")
        run_id = preview["run_id"]
        statements = (
            "UPDATE orchpact_runs SET owner_id = 'another-payer' WHERE run_id = %s",
            "UPDATE orchpact_runs SET program = '{}' WHERE run_id = %s",
            "UPDATE orchpact_waits SET candidate = '{}' WHERE run_id = %s",
            "UPDATE orchpact_waits SET closed = false WHERE run_id = %s",
            "UPDATE orchpact_receipts SET response = '{}' WHERE run_id = %s",
            "UPDATE orchpact_acceptances SET policy = 'different' WHERE run_id = %s",
        )
        for statement in statements:
            with self.subTest(statement=statement):
                with self.assertRaises(psycopg.errors.RaiseException):
                    with self.store.transaction() as conn:
                        conn.execute(statement, (run_id,))
        self.assertEqual(submit(self.engine, preview, "confirm", "confirm"), final)

    def test_storage_rejects_acceptance_using_a_consumed_revision_event(self):
        preview = self.start("text")
        revised = submit(self.engine, preview, "revise", "revise", note="拆分第一段")
        run_id = preview["run_id"]
        with self.store.transaction() as conn:
            old_event = conn.execute("""
                SELECT event_id::text FROM orchpact_waits WHERE run_id=%s AND wait_id=%s
            """, (run_id, preview["binding"]["wait_id"])).fetchone()["event_id"]
        forged = {"candidate": preview["candidate"], "binding": preview["binding"], "event_id": old_event,
                  "actor_id": OWNER["actor_id"], "policy": "owner_confirmed"}
        with self.assertRaisesRegex(ValueError, "persisted candidate and confirmation"):
            with self.store.transaction() as conn:
                self.store.record_acceptance(conn, run_id, forged)
        self.assertCounts(revised, waits=2, open_waits=1, acceptances=0, receipts=1)
