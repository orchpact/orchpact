"""Stable, operator-verified accounts for independent review on the browser host."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
import io
import json
import os
from threading import Barrier
import unittest
from unittest.mock import patch

import psycopg

from orchpact.__main__ import main
from orchpact.store import PostgresStore
from pg_cluster import isolated_postgres


class WorkspaceIdentityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dsn = cls.enterClassContext(isolated_postgres())
        cls.store = PostgresStore(cls.dsn)
        cls.store.install()

    def setUp(self):
        self.ws = self.id()
        self.reader = "reader:" + "9" * 64

    def test_admin_links_multiple_devices_to_one_account_scoped_to_workspace(self):
        env = {"ORCHPACT_DATABASE_URL": self.dsn}
        with patch.dict(os.environ, env), redirect_stdout(io.StringIO()) as output:
            for device in (self.reader, "reader:" + "a" * 64):
                args = ["identities", "link", "--workspace", self.ws, "--principal", "emp-23", "--reader", device]
                self.assertEqual(main(args), 0)
                self.assertEqual(main(args), 0)
                self.assertEqual(self.store.resolve_identity(self.ws, device), "account:emp-23")
            self.assertEqual(main(["roles", "grant", "--workspace", self.ws, "--actor", "account:emp-23",
                                   "--role", "auditor"]), 0)
        self.assertEqual(json.loads(output.getvalue().splitlines()[0])["actor"], "account:emp-23")
        self.assertIsNone(self.store.resolve_identity(self.ws, "reader:" + "b" * 64))
        self.assertIsNone(self.store.resolve_identity("other", self.reader))
        self.store.link_identity("other", self.reader, "someone-else")
        self.assertEqual(self.store.resolve_identity("other", self.reader), "account:someone-else")
        with self.store.transaction() as conn:
            self.assertTrue(self.store.has_role(conn, self.ws, "account:emp-23", "auditor"))

    def test_concurrent_conflicting_registration_cannot_reassign_a_reader(self):
        start = Barrier(2)

        def register(principal):
            start.wait(timeout=5)
            try:
                return self.store.link_identity(self.ws, self.reader, principal)
            except ValueError:
                return None

        with ThreadPoolExecutor(max_workers=2) as workers:
            actors = list(workers.map(register, ("employee-a", "employee-b")))
        self.assertEqual(actors.count(None), 1)
        winner = self.store.resolve_identity(self.ws, self.reader)
        self.assertIn(winner, {"account:employee-a", "account:employee-b"})
        self.assertIn(winner, actors)
        for statement in ["UPDATE orchpact_reader_accounts SET principal_id='changed'", "DELETE FROM orchpact_reader_accounts"]:
            with self.assertRaises(psycopg.Error), self.store.transaction() as conn:
                conn.execute(statement + " WHERE workspace_id=%s AND reader_id=%s", (self.ws, self.reader))

    def test_principal_cannot_be_a_browser_identity_and_anonymous_session_cannot_receive_role(self):
        for reader in ["reader:" + "f" * 63, "reader:" + "A" * 64, "account:a", "aaaa", None]:
            with self.subTest(reader=reader), self.assertRaises(ValueError):
                self.store.link_identity(self.ws, reader, "staff-1")
        for principal in [self.reader, "account:staff-1", " owner", "", "a" * 129, None]:
            with self.subTest(principal=principal), self.assertRaises(ValueError):
                self.store.link_identity(self.ws, self.reader, principal)
        with self.assertRaises(ValueError):
            self.store.grant_role(self.ws, self.reader, "auditor")
        self.assertIsNone(self.store.resolve_identity(self.ws, self.reader))
