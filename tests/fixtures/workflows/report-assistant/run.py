"""Operate the local offline report assistant against a dedicated PostgreSQL database."""

import argparse
from base64 import b64decode
from hashlib import sha256
import json
import os
from pathlib import Path
import sys

import psycopg

from offline_bindings import offline_bindings

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from legacy_host import LegacyExecutor as Executor
from orchpact.machine import ExecutionError
from orchpact.store import PostgresStore
from orchpact.workspace_models import WorkspaceModels


# The demo runs as one local user. A web host would obtain these from its authenticated session.
IDENTITY = {"workspace_id": "report-demo", "actor_id": "local-owner"}


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def preview_bytes(view):
    if not isinstance(view, dict) or not isinstance(view.get("candidate"), dict):
        raise ValueError("Expected a saved report preview or delivery.")
    candidate, binding = view["candidate"], view["binding"]
    payload = candidate["payload"]
    if candidate["tag"] == "text":
        data = payload.encode("utf-8")
    elif candidate["tag"] == "docx":
        data = b64decode(payload["data"], validate=True)
    else:
        raise ValueError("Unknown report format.")
    if (view["run_id"] != binding["instance_id"] or candidate["candidate_id"] != binding["candidate_id"]
            or candidate["source"]["revision_id"] != binding["source_revision"]
            or sha256(data).hexdigest() != binding["payload_sha256"]):
        raise ValueError("The saved preview does not match its candidate binding.")
    return data


def arguments():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init", help="Install tables in ORCHPACT_DEMO_DATABASE_URL.")
    start = commands.add_parser("start", help="Start from a compiled IR file.")
    start.add_argument("program", type=Path)
    start.add_argument("--topic", required=True)
    start.add_argument("--material", required=True)
    start.add_argument("--request-key", help="Stable command key, required for configured workspace models")
    start.add_argument("--format", choices=["text", "docx"], default="text")
    show = commands.add_parser("show", help="Read a persisted preview or delivery.")
    show.add_argument("run_id")
    show.add_argument("--output", type=Path, help="Write the exact preview or delivery bytes to a new file.")
    for action in ("revise", "confirm"):
        command = commands.add_parser(action, help=f"Submit {action} for a saved preview.")
        command.add_argument("preview", type=Path)
        command.add_argument("--request-key", required=True, help="Reuse this key when retrying the same action.")
        if action == "revise":
            command.add_argument("--note", required=True)
    return parser.parse_args()


def run(args):
    dsn = os.getenv("ORCHPACT_DEMO_DATABASE_URL")
    if not dsn:
        raise ValueError("Set ORCHPACT_DEMO_DATABASE_URL to a dedicated demo database.")
    store = PostgresStore(dsn)
    if args.command == "init":
        store.install()
        return {"status": "initialized"}
    secrets_dir = os.environ.get("ORCHPACT_MODEL_SECRET_DIR") or Path(__file__).resolve().parents[4] / "runtime/model-secrets"
    engine = Executor(store, offline_bindings(), models=WorkspaceModels(store, secret_dir=secrets_dir))
    if args.command == "start":
        return engine.start(read_json(args.program), {"topic": args.topic, "material": args.material,
                                                     "format": args.format}, **IDENTITY, request_key=args.request_key)
    if args.command == "show":
        result = engine.get(args.run_id, **IDENTITY)
        if args.output:
            data = preview_bytes(result)
            with args.output.open("xb") as target:
                target.write(data)
        return result
    view = read_json(args.preview)
    preview_bytes(view)
    if view.get("status") != "waiting":
        raise ValueError("This file must be the saved waiting preview that you reviewed.")
    revise = args.command == "revise"
    action = {"kind": args.command, "binding": view["binding"], "fields": {"note": args.note} if revise else {}}
    return engine.submit(view["run_id"], action, **IDENTITY, request_key=args.request_key,
                         channel="form" if revise else "explicit_confirmation")


def main():
    args = arguments()
    try:
        print(json.dumps(run(args), ensure_ascii=False, indent=2))
    except ExecutionError as error:
        print(f"{error.code}: {error}", file=sys.stderr)
    except psycopg.Error as error:
        print(f"PostgreSQL: {error.diag.message_primary or type(error).__name__}", file=sys.stderr)
    except (ValueError, OSError, KeyError, TypeError, AttributeError) as error:
        print(f"Report assistant: {error}", file=sys.stderr)
    else:
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
