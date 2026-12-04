"""Exercise the canvas, a real role grant, two browser identities and the DOC-08 Word download."""
from contextlib import ExitStack
import os
import subprocess
import sys

from orchpact.canvas import create_app_server, create_server
from intervention_fixture import ROOT, doc08_host
from test_application_http import listening


def main():
    with ExitStack() as stack:
        dsn, _, editor, public, _ = stack.enter_context(doc08_host())
        port = stack.enter_context(listening(create_app_server(public, port=0)))
        editor.app_origin = f"http://127.0.0.1:{port}"
        canvas = stack.enter_context(listening(create_server(editor, port=0, app_origin=editor.app_origin)))
        env = dict(os.environ, CANVAS_URL=f"http://127.0.0.1:{canvas}/", ORCHPACT_DATABASE_URL=dsn,
                   TEST_ADMIN_PYTHON=sys.executable)
        subprocess.run(["node", "frontend/test/browser-intervention.mjs"], cwd=ROOT, check=True, env=env, timeout=180)


if __name__ == "__main__":
    main()
