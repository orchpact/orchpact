"""Disposable loopback PostgreSQL for local development with a cached Docker image."""
from contextlib import contextmanager
import os
import secrets
import subprocess
import time
from uuid import uuid4

import psycopg
from psycopg.conninfo import make_conninfo


@contextmanager
def docker_postgres(image):
    """Run a locally cached PostgreSQL image in a private, disposable container."""
    name = f"orchpact-pg-test-{uuid4().hex}"
    password = secrets.token_urlsafe(32)
    env = dict(os.environ, POSTGRES_PASSWORD=password)
    def docker(*args):
        return subprocess.run(["docker", *args], env=env, capture_output=True, text=True,
                              timeout=50, check=True).stdout.strip()

    docker("run", "--detach", "--rm", "--pull=never", "--name", name,
           "--tmpfs", "/var/lib/postgresql", "--publish", "127.0.0.1::5432",
           "--env", "POSTGRES_USER=orchpact_test", "--env", "POSTGRES_PASSWORD", image)
    try:
        host, port = docker("port", name, "5432/tcp").split(":")
        if host != "127.0.0.1":
            raise RuntimeError("test database port must be bound to loopback")
        dsn = make_conninfo(host=host, port=port, user="orchpact_test", password=password,
                            dbname="postgres", connect_timeout=2)
        deadline = time.monotonic() + 30
        while True:
            try:
                with psycopg.connect(dsn):
                    break
            except psycopg.OperationalError:
                if time.monotonic() >= deadline:
                    raise RuntimeError("test PostgreSQL container did not become ready")
                time.sleep(0.1)
        yield dsn
    finally:
        docker("stop", "--time", "5", name)
