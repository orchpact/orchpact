import json
import unittest
from pathlib import Path

from orchpact.review import BIND_FIELDS, ReviewError, validate_action


class ReportReviewTests(unittest.TestCase):
    def setUp(self):
        example = Path(__file__).resolve().parents[1] / "tests/fixtures/workflows/report-assistant/workflow.json"
        self.form = json.loads(example.read_text(encoding="utf-8"))["review"]
        self.wait = {
            "owner_id": "alice", "status": "open", "instance_id": "report-1",
            "wait_id": "wait-2", "candidate_id": "draft-2", "source_revision": 2,
            "payload_sha256": "a" * 64,
        }

    def action(self, kind="confirm", **fields):
        return {"kind": kind, "binding": {key: self.wait[key] for key in BIND_FIELDS}, "fields": fields}

    def check(self, action, *, actor_id="alice", channel="explicit_confirmation"):
        return validate_action(self.form, self.wait, action, actor_id=actor_id, channel=channel)

    def rejected(self, code, action, **trusted):
        with self.assertRaises(ReviewError) as ctx:
            self.check(action, **trusted)
        self.assertEqual(ctx.exception.code, code)

    def test_accepts_current_confirmation_and_preserves_binding(self):
        request = self.action()
        result = self.check(request)
        self.assertEqual(result.kind, "confirm")
        self.assertEqual(result.channel, "explicit_confirmation")
        self.assertEqual(result.actor_id, "alice")
        request["binding"]["candidate_id"] = "other"
        self.assertEqual(result.binding["candidate_id"], "draft-2")

    def test_revision_channels_and_field_values(self):
        for channel in ("form", "interpreted_text"):
            with self.subTest(channel=channel):
                result = self.check(self.action("revise", note="补上来源"), channel=channel)
                self.assertEqual(result.fields, {"note": "补上来源"})
                self.assertEqual(result.binding["candidate_id"], "draft-2")

    def test_old_candidate_or_wait_with_identical_content(self):
        for kind, fields, channel in (("confirm", {}, "explicit_confirmation"),
                                      ("revise", {"note": "补上来源"}, "form")):
            for key, old in (("wait_id", "wait-1"), ("candidate_id", "draft-1"),
                             ("source_revision", 1), ("instance_id", "report-2")):
                with self.subTest(kind=kind, key=key):
                    action = self.action(kind, **fields)
                    action["binding"][key] = old
                    self.rejected("stale_binding", action, channel=channel)

    def test_digest_and_exact_revision_type_checked(self):
        self.wait["source_revision"] = 1
        for key, value in (("payload_sha256", "b" * 64), ("source_revision", True)):
            with self.subTest(key=key):
                action = self.action()
                action["binding"][key] = value
                self.rejected("stale_binding", action)

    def test_all_binding_fields_required(self):
        for key in BIND_FIELDS:
            with self.subTest(key=key):
                action = self.action()
                del action["binding"][key]
                self.rejected("invalid_binding", action)

    def test_wrong_actor_and_closed_wait(self):
        self.rejected("wrong_actor", self.action(), actor_id="mallory")
        self.wait["status"] = "consumed"
        self.rejected("wait_closed", self.action())

    def test_confirm_requires_server_observed_explicit_interaction(self):
        for channel in ("interpreted_text", "form"):
            with self.subTest(channel=channel):
                self.rejected("wrong_channel", self.action(), channel=channel)
        action = self.action()
        action["channel"] = "explicit_confirmation"
        self.rejected("invalid_action", action, channel="interpreted_text")
        self.rejected("invalid_fields", self.action(explicit_confirmation=True))
        action = self.action()
        action["actor_id"] = "alice"
        self.rejected("wrong_actor", action, actor_id="mallory")

    def test_revision_requires_nonblank_note_and_exact_fields(self):
        for fields in ({}, {"note": " \n"}, {"note": None}, {"note": "ok", "owner_id": "alice"}):
            with self.subTest(fields=fields):
                self.rejected("invalid_fields", self.action("revise", **fields), channel="form")
