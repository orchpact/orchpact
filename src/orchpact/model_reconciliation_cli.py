"""Trusted operator commands for unresolved, potentially paid provider effects."""

import json
import os
from pathlib import Path

from .model_calls import pending_model_calls, reconcile_model_failure, reconcile_model_result
from .store import PostgresStore


def add_commands(commands):
    calls = commands.add_parser("model-calls", help="Reconcile paid provider calls using verified evidence")
    actions = calls.add_subparsers(dest="operation", required=True)
    pending = actions.add_parser("pending", help="List unresolved call IDs and their frozen implementations")
    pending.add_argument("--workspace", required=True)
    pending.add_argument("--call", help="Filter by the call ID shown in the failed request")
    pending.add_argument("--limit", type=int, default=100)
    reconcile = actions.add_parser("reconcile", help="Persist the verified terminal outcome without contacting the provider")
    reconcile.add_argument("--workspace", required=True)
    reconcile.add_argument("--call", required=True)
    reconcile.add_argument("--implementation", required=True)
    reconcile.add_argument("--receipt", required=True, help="Verified provider receipt or investigation reference")
    reconcile.add_argument("--outcome", required=True,
                           choices=("success", "not-executed", "rejected", "invalid-response"))
    reconcile.add_argument("--result-file", type=Path,
                           help="For success, a JSON object for a runtime call or a JSON string for an author call")


def execute(args):
    dsn = os.getenv("ORCHPACT_DATABASE_URL") or os.getenv("ORCHPACT_DEMO_DATABASE_URL")
    if not dsn:
        raise ValueError("核对模型调用需要受信宿主的 ORCHPACT_DATABASE_URL 或用于演练的 ORCHPACT_DEMO_DATABASE_URL。")
    store = PostgresStore(dsn)
    if args.operation == "pending":
        result = pending_model_calls(store, workspace_id=args.workspace, call_id=args.call, limit=args.limit)
    else:
        evidence = {"workspace_id": args.workspace, "call_id": args.call, "implementation_id": args.implementation,
                    "provider_receipt": args.receipt}
        if args.outcome == "success":
            if args.result_file is None:
                raise ValueError("登记成功回执须提供 --result-file。")
            response = json.loads(args.result_file.read_text(encoding="utf-8"))
            reconcile_model_result(store, **evidence, result=response)
        else:
            if args.result_file is not None:
                raise ValueError("失败回执只需已核实的终态与供应商凭据。")
            reconcile_model_failure(store, **evidence, outcome=args.outcome)
        result = {"workspace": args.workspace, "call_id": args.call, "outcome": args.outcome}
    print(json.dumps(result, ensure_ascii=False))
    return 0
