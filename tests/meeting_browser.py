"""Build a rule wheel and run the blank-canvas story on disposable loopback services."""
from contextlib import ExitStack
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from pg_cluster import isolated_postgres
from plugin_fixture import installed_plugin
from workspace_model_fixture import report_model

ROOT = Path(__file__).resolve().parents[1]


def main():
    with ExitStack() as stack:
        dsn = stack.enter_context(isolated_postgres(legacy_metering=True))
        site = stack.enter_context(installed_plugin("action-owner-check"))
        model_site = stack.enter_context(installed_plugin("text-model"))
        model = stack.enter_context(report_model())
        temp = Path(stack.enter_context(TemporaryDirectory()))
        # Keep plugins installed in the contributor's interpreter out of discovery.
        # Load only the packaged test wheel and this checkout in the disposable host.
        venv = temp / "venv"
        env = dict(os.environ, ORCHPACT_DEMO_DATABASE_URL=dsn, ORCHPACT_MODEL_SECRET_DIR=str(temp / "secrets"),
                   ORCHPACT_FRONTEND_DIR=str(ROOT / "frontend/src/orchpact_frontend/assets"),
                   UV_PROJECT_ENVIRONMENT=str(venv), PYTHONPATH=os.pathsep.join([str(ROOT / "src"), site, model_site, os.environ["PYTHONPATH"]]))
        subprocess.run(["uv", "sync", "--offline", "--frozen", "--no-install-project", "--python", sys.executable],
                       cwd=ROOT, env=env, check=True)
        service = subprocess.Popen([venv / "bin/python", "-B", "tests/fixtures/workflows/report-assistant/canvas.py", "--port", "0"],
                                   cwd=ROOT, env=env, stdout=subprocess.PIPE, text=True)
        try:
            canvas = service.stdout.readline().strip().removeprefix("Orchpact canvas: ")
            if not canvas.startswith("http://127.0.0.1:"):
                raise RuntimeError("Disposable author service failed to start")
            subprocess.run(["npm", "run", "--prefix", "frontend", "test:meeting"], cwd=ROOT, check=True, timeout=180,
                           env=dict(os.environ, CANVAS_URL=canvas, MODEL_FIXTURE_URL=model.endpoint))
        finally:
            service.terminate()
            service.wait(timeout=30)
            service.stdout.close()


if __name__ == "__main__":
    main()
