"""Public application contract from the first supplement to the exact approved DOC-08 file."""

from base64 import b64decode
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from threading import Barrier
import unittest
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from orchpact.app_http import RequestError
from orchpact.executor import ExecutionError
from intervention_fixture import EXAMPLE, ROLE, doc08_host, publish_trial


class Doc08InterventionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _, cls.store, editor, cls.public, definition = cls.enterClassContext(doc08_host())
        release = publish_trial(editor, definition)
        cls.path = "/api" + release["url"]

    def call(self, who, method, tail, body=None):
        return self.public.dispatch(method, self.path + tail, body, actor_id=who)

    def test_return_and_reapproval_of_exact_material_in_template(self):
        applicant, reviewer = "applicant", "assigned-reviewer"
        for who in [applicant, reviewer]:
            self.store.grant_role("report-demo", who, ROLE)
        self.store.grant_role("other-workspace", "other-reviewer", ROLE)
        project = "演练 & 交付"
        start = self.call(applicant, "POST", "/runs", {"inputs": {"project": project}, "request_key": "start"})
        path = "/runs/" + start["run_id"]
        self.assertEqual(set(start["actions"]), {"submit_material"})

        def action(who, view, kind, key, fields=None):
            return self.call(who, "POST", path + ("/confirm" if kind == "approve" else "/actions"),
                             {"binding": view["binding"], "kind": kind, "request_key": key, "fields": fields or {}})

        def denied(code, fn, *args):
            with self.assertRaises(ExecutionError) as caught:
                fn(*args)
            self.assertEqual(caught.exception.code, code)

        denied("unknown_action", action, applicant, start, "approve", "skip")
        with self.assertRaises(RequestError):
            self.call(applicant, "POST", path + "/actions", {"actor_id": reviewer, "role": ROLE,
                      "binding": start["binding"], "kind": "submit_material", "fields": {"material": "x"}, "request_key": "x"})
        waiting = action(applicant, start, "submit_material", "supplement", {"material": "第一稿：缺少恢复证据"})
        self.assertFalse(waiting["can_act"])
        self.assertNotIn("binding", waiting)
        self.assertEqual(waiting, action(applicant, start, "submit_material", "supplement", {"material": "第一稿：缺少恢复证据"}))
        self.assertEqual(self.call(applicant, "GET", "/inbox")["items"], [])
        self.assertEqual(self.call("other-reviewer", "GET", "/inbox")["items"], [])
        denied("not_found", self.call, "other-reviewer", "GET", path)
        first = self.call(reviewer, "GET", path)
        self.assertEqual(self.call(reviewer, "GET", "/inbox")["items"][0]["binding"], first["binding"])
        self.assertEqual(set(first["actions"]), {"approve", "return_material"})
        denied("wrong_actor", action, applicant, first, "approve", "self")
        denied("invalid_fields", action, reviewer, first, "return_material", "empty", {"reason": " "})
        returned = action(reviewer, first, "return_material", "reject", {"reason": "请附演练记录号"})
        self.assertEqual(returned["status"], "submitted")
        self.assertEqual(self.call(reviewer, "GET", "/inbox")["items"], [])
        new_request = self.call(applicant, "GET", path)
        self.assertEqual(new_request["candidate"]["payload"], "请附演练记录号")
        approved = "记录 R-2026-08\n复核 <A&B> 通过，原文保留 {{rollback}}"
        action(applicant, new_request, "submit_material", "resubmit", {"material": approved})
        current = self.call(reviewer, "GET", path)
        self.assertEqual(current["candidate"]["payload"], approved)
        self.assertNotEqual(first["binding"]["candidate_id"], current["binding"]["candidate_id"])
        denied("stale_binding", action, reviewer, first, "approve", "stale")
        denied("wrong_actor", action, applicant, current, "approve", "self-new")
        with self.store.transaction() as conn:
            self.assertEqual(conn.execute("SELECT count(*) AS n FROM orchpact_acceptances WHERE run_id=%s",
                                          (start["run_id"],)).fetchone()["n"], 0)

        barrier = Barrier(2)

        def approve():
            barrier.wait(timeout=10)
            return action(reviewer, current, "approve", "approval")

        with ThreadPoolExecutor(2) as pool:
            futures = [pool.submit(approve) for _ in range(2)]
            one, retry = [future.result(timeout=15) for future in futures]
        self.assertEqual(one, retry)
        self.assertEqual(set(one), {"status", "event_id", "action", "run_id"})
        self.assertEqual(self.call(reviewer, "GET", "/inbox")["items"], [])
        denied("not_found", self.call, reviewer, "GET", path)
        done = self.call(applicant, "GET", path)
        self.assertEqual(done["status"], "completed")
        with self.store.transaction() as conn:
            rows = conn.execute("SELECT candidate_id::text, actor_id FROM orchpact_acceptances WHERE run_id=%s",
                                (start["run_id"],)).fetchall()
            self.assertEqual(rows, [{"candidate_id": current["binding"]["candidate_id"], "actor_id": reviewer}])
            self.assertEqual(conn.execute("SELECT count(*) AS n FROM orchpact_receipts WHERE run_id=%s",
                                          (start["run_id"],)).fetchone()["n"], 4)
        template = EXAMPLE / "word-plugin/src/orchpact_doc08_word/DOC-08.docx"
        with ZipFile(BytesIO(b64decode(done["result"]["data"], validate=True))) as word, ZipFile(template) as original:
            self.assertEqual(word.namelist(), original.namelist())
            self.assertEqual(word.read("word/styles.xml"), original.read("word/styles.xml"))
            content = ET.fromstring(word.read("word/document.xml"))
            text = "\n".join(el.text or "" for el in content.findall(".//{*}t"))
            self.assertIn(project, text)
            self.assertIn(approved, text)
            self.assertIn("DOC-08 备份恢复与升级回退", text)
            self.assertNotIn("第一稿", text)
            self.assertNotIn("{{restore_check}}", text)

    def test_independent_review_requires_a_stable_account_across_browser_sessions(self):
        from hashlib import sha256

        def reader(device):
            return "reader:" + sha256(device.encode()).hexdigest()

        def browser(device, method, tail, body=None):
            return self.public.dispatch(method, self.path + tail, body, actor_id=reader(device), session_reader=True)

        first, second, separate = "laptop", "tablet", "staff-peer"
        for device in (first, second):
            self.store.link_identity("report-demo", reader(device), "employee-a")
        self.store.link_identity("report-demo", reader(separate), "employee-b")
        for account in ("account:employee-a", "account:employee-b"):
            self.store.grant_role("report-demo", account, ROLE)
        self.assertEqual(browser(second, "GET", "/me")["actor_id"], "account:employee-a")
        unknown = browser("fresh-browser", "GET", "/me")
        self.assertTrue(unknown["identity_required"])
        self.assertFalse(unknown["linked"])
        command = {"inputs": {"project": "多设备隔离"}, "request_key": "start"}
        with self.assertRaises(RequestError) as unregistered:
            browser("fresh-browser", "POST", "/runs", command)
        self.assertEqual(unregistered.exception.status, 403)
        first_wait = browser(first, "POST", "/runs", command)
        run = "/runs/" + first_wait["run_id"]
        browser(second, "POST", run + "/actions", {"kind": "submit_material", "binding": first_wait["binding"],
                "fields": {"material": "恢复演练记录"}, "request_key": "sent"})
        external = browser(separate, "GET", run)
        self.assertFalse(browser(second, "GET", run)["can_act"])
        self.assertEqual(browser(second, "GET", "/inbox")["items"], [])
        approve = {"kind": "approve", "binding": external["binding"], "fields": {}, "request_key": "approve"}
        with self.assertRaises(ExecutionError) as denied:
            browser(second, "POST", run + "/confirm", approve)
        self.assertEqual(denied.exception.code, "wrong_actor")
        self.assertEqual(browser(separate, "POST", run + "/confirm", approve)["status"], "submitted")
        self.assertEqual(browser(first, "GET", run)["status"], "completed")
