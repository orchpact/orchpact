"""Published links and editor commands have distinct HTTP surfaces and server-issued identities."""

from contextlib import contextmanager
from http.client import HTTPConnection
from pathlib import Path
from http.cookies import SimpleCookie
import json
import re
from threading import Thread
import unittest
from unittest.mock import Mock

from orchpact.canvas import create_app_server, create_server


PAGE = "/apps/report-assistant/v/1"
API = "/api" + PAGE


@contextmanager
def listening(server):
    server.frontend_dir = Path(__file__).resolve().parents[1] / "frontend/src/orchpact_frontend/assets"
    with server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
        thread.start()
        try:
            yield server.server_port
        finally:
            server.shutdown()
            thread.join()


def request(port, path, *, body=None, headers=None):
    client = HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        if body is None:
            client.request("GET", path, headers=headers or {})
        else:
            client.request("POST", path, body=json.dumps(body),
                           headers={"Content-Type": "application/json", **(headers or {})})
        result = client.getresponse()
        return result.status, dict(result.getheaders()), result.read().decode()
    finally:
        client.close()


class ApplicationHTTPTests(unittest.TestCase):
    def setUp(self):
        self.app = Mock()
        self.app.dispatch.return_value = {"status": "waiting"}
        self.app_port = self.enterContext(listening(create_app_server(self.app)))
        self.origin = f"http://127.0.0.1:{self.app_port}"
        self.canvas = Mock()
        self.canvas.dispatch.return_value = {"version": 1}
        self.author_port = self.enterContext(listening(create_server(self.canvas, port=0, app_origin=self.origin)))

    def enter_app(self):
        status, headers, html = request(self.app_port, PAGE)
        self.assertEqual(status, 200)
        self.assertNotIn('name="canvas-token"', html)
        self.assertNotIn("/assets/app.js", html)
        token = re.search(r'name="app-token" content="([^"]+)"', html)[1]
        cookie = SimpleCookie(headers["Set-Cookie"])["orchpact_reader"]
        self.assertTrue(cookie["httponly"])
        self.assertEqual(cookie["samesite"], "Lax")
        return {"X-App-Token": token, "Cookie": "orchpact_reader=" + cookie.value}

    def test_bookmark_redirect_preserves_run_and_user_origin_excludes_canvas(self):
        url = PAGE + "?run=6de8f3e6-670a-48df-95ff-1f0ec37491ce"
        status, headers, _ = request(self.author_port, url)
        self.assertEqual((status, headers["Location"]), (303, self.origin + url))
        reader = self.enter_app()
        trace = "/runs/6de8f3e6-670a-48df-95ff-1f0ec37491ce/trace/write%402/outline"
        for path in ("/", "/assets/app.js", "/api/releases", "/api/workflow", "/api/plugins", "/api/parse", "/api/model",
                     "/api" + trace, "/api/trials?limit=1", "/api/trials/6de8f3e6-670a-48df-95ff-1f0ec37491ce/inputs",
                     "/api/trials/6de8f3e6-670a-48df-95ff-1f0ec37491ce/nodes",
                     "/api/applications/meeting-actions/trials/6de8f3e6-670a-48df-95ff-1f0ec37491ce/export"):
            self.assertEqual(request(self.app_port, path, headers=reader)[0], 404)
        publish_trial = "/api/trials/6de8f3e6-670a-48df-95ff-1f0ec37491ce/publish"
        for path in ("/api/releases", "/api/parse", "/api/model", publish_trial, "/api/applications/import"):
            self.assertEqual(request(self.app_port, path, body={}, headers=reader)[0], 404)
        self.assertEqual(request(self.author_port, "/api/releases", body={}, headers=reader)[0], 403)
        self.assertEqual(request(self.author_port, publish_trial, body={}, headers=reader)[0], 403)
        self.assertEqual(request(self.author_port, "/api/applications/import", body={}, headers=reader)[0], 403)
        self.app.dispatch.assert_not_called()
        self.canvas.dispatch.assert_not_called()

    def test_author_history_forwards_the_pagination_cursor(self):
        page = "/api/trials?limit=3&cursor=6de8f3e6-670a-48df-95ff-1f0ec37491ce"
        status, headers, _ = request(self.author_port, page)
        self.assertEqual((status, headers["Cache-Control"]), (200, "no-store"))
        self.canvas.dispatch.assert_called_once_with("GET", page)

    def test_author_trace_preserves_unusual_provider_text_and_does_not_cache_it(self):
        trace = "/api/runs/6de8f3e6-670a-48df-95ff-1f0ec37491ce/trace/write%402/outline"
        raw = "引号和换行\n" + chr(0xD800) + chr(0)
        self.canvas.dispatch.return_value = {"calls": [{"raw_response": raw}]}
        status, headers, data = request(self.author_port, trace)
        self.assertEqual(status, 200)
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual(json.loads(data)["calls"][0]["raw_response"], raw)

    def test_reader_cookie_scopes_requests_and_survives_reopening(self):
        reader = self.enter_app()
        self.assertEqual(request(self.app_port, API, headers=reader)[0], 200)
        first_owner = self.app.dispatch.call_args.kwargs["actor_id"]
        self.assertNotIn(first_owner, reader["Cookie"])
        _, headers, _ = request(self.app_port, PAGE, headers=reader)
        self.assertNotIn("Set-Cookie", headers)
        self.assertEqual(request(self.app_port, API + "/runs", body={"inputs": {}}, headers=reader)[0], 200)
        self.assertEqual(self.app.dispatch.call_args.kwargs["actor_id"], first_owner)
        other = self.enter_app()
        self.assertEqual(request(self.app_port, API, headers=other)[0], 200)
        self.assertNotEqual(self.app.dispatch.call_args.kwargs["actor_id"], first_owner)
        self.app.dispatch.reset_mock()
        for headers in ({"Cookie": reader["Cookie"]}, {"X-App-Token": reader["X-App-Token"]},
                        {**reader, "Origin": f"http://127.0.0.1:{self.author_port}"}):
            self.assertEqual(request(self.app_port, API + "/runs", body={}, headers=headers)[0], 403)
        self.app.dispatch.assert_not_called()

    def test_headless_session_keeps_origin_and_actor_boundaries(self):
        from unittest.mock import patch
        # Simulate a core-only installation even on a developer machine with the UI installed.
        with patch("orchpact.web_assets.files", side_effect=ModuleNotFoundError):
            with create_app_server(self.app) as server:
                with listening(server) as port:
                    server.frontend_dir = None
                    with patch.dict("os.environ", {"ORCHPACT_FRONTEND_DIR": ""}):
                        self.assertEqual(request(port, PAGE)[0], 503)
                        status, headers, data = request(port, "/api/session")
                        self.assertEqual(status, 200)
                        session = json.loads(data)
                        self.assertEqual(session["surface"], "app")
                        reader = {"Cookie": headers["Set-Cookie"].split(";")[0], "X-App-Token": session["token"]}
                        self.assertEqual(request(port, API + "/runs", headers=reader, body={"inputs": {}})[0], 200)
                        self.assertEqual(request(port, "/api/session", headers={"Origin": "https://other.example"})[0], 403)
                        self.assertEqual(request(port, "/api/workflow", headers=reader)[0], 404)
