"""Isolated PostgreSQL servers for executor acceptance tests."""

from contextlib import contextmanager, nullcontext
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


from psycopg.conninfo import make_conninfo

from dev_postgres import docker_postgres
from plugin_fixture import legacy_policy_installed


@contextmanager
def isolated_postgres(*, legacy_metering=False):
    with legacy_policy_installed() if legacy_metering else nullcontext():
        with _server() as dsn:
            yield dsn


@contextmanager
def _server():
    image = os.environ.get("ORCHPACT_TEST_PG_IMAGE")
    if image:
        with docker_postgres(image) as dsn:
            yield dsn
        return

    bindir = os.environ.get("ORCHPACT_PG_BIN")
    binaries = {}
    for name in ("initdb", "pg_ctl"):
        binary = str(Path(bindir) / name) if bindir else shutil.which(name)
        if not binary or not os.access(binary, os.X_OK):
            message = f"PostgreSQL tests require {name}; set ORCHPACT_PG_BIN to the binary directory"
            if os.environ.get("ORCHPACT_REQUIRE_POSTGRES") == "1" or bindir:
                raise RuntimeError(message)
            raise unittest.SkipTest(message)
        binaries[name] = binary

    # A short private directory fits the Unix socket path limit on macOS and Linux.
    with tempfile.TemporaryDirectory(prefix="opg-", dir="/tmp") as root:
        data = Path(root) / "data"
        log = Path(root) / "postgres.log"
        env = {k: v for k, v in os.environ.items() if not k.startswith("PG")}
        env["LC_ALL"] = "C"

        def run(*args):
            result = subprocess.run(args, env=env, text=True, stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, timeout=40)
            if result.returncode:
                diagnostics = log.read_text()[-4000:] if log.exists() else ""
                raise RuntimeError(f"{Path(args[0]).name} failed:\n{result.stdout}\n{diagnostics}")

        run(binaries["initdb"], "-D", str(data), "-A", "trust", "-U", "orchpact_test",
            "-E", "UTF8", "--locale=C", "--no-sync")
        with (data / "postgresql.conf").open("a", encoding="utf-8") as config:
            config.write(f"\nlisten_addresses = ''\nunix_socket_directories = '{root}'\nport = 5432\n")
        run(binaries["pg_ctl"], "-D", str(data), "-l", str(log), "-w", "-t", "20", "start")
        try:
            yield make_conninfo(host=root, port=5432, dbname="postgres", user="orchpact_test",
                                connect_timeout=5)
        finally:
            run(binaries["pg_ctl"], "-D", str(data), "-w", "-t", "20", "-m", "fast", "stop")
