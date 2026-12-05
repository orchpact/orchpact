"""Honor financial commitments in pre-plugin runs and explicit legacy deployments."""

from orchpact.machine import ExecutionError


SCHEMA = """
CREATE TABLE IF NOT EXISTS orchpact_workspace_quotas (
    workspace_id text PRIMARY KEY,
    credit_limit bigint NOT NULL CHECK (credit_limit >= 0)
);
CREATE INDEX IF NOT EXISTS orchpact_model_calls_workspace_usage
    ON orchpact_model_calls (workspace_id)
    WHERE failure_code IS DISTINCT FROM 'model_request_rejected';
"""


def installed(conn):
    return conn.execute("SELECT to_regclass('orchpact_workspace_quotas') IS NOT NULL AS present").fetchone()["present"]


def _usage(conn, workspace):
    return conn.execute("""
        SELECT count(*) AS credits FROM orchpact_model_calls
        WHERE workspace_id=%s AND failure_code IS DISTINCT FROM 'model_request_rejected'
          AND (reserved_credits = 1 OR (purpose = 'author' AND implementation_id LIKE 'workspace-model:%%'))
    """, (workspace,)).fetchone()["credits"]


def reserve_workspace_credit(conn, workspace, *, required):
    # The reservation is inserted in this same transaction. Counting under the quota lock
    # covers independent runs and author calls and keeps unknown effects reserved.
    if not installed(conn):
        if required:
            raise ExecutionError("原工作空间的累计模型额度配置缺失。", code="workspace_quota_required")
        return
    limit = conn.execute("""
        SELECT credit_limit FROM orchpact_workspace_quotas WHERE workspace_id=%s FOR UPDATE
    """, (workspace,)).fetchone()
    if limit is None and required:
        raise ExecutionError("工作空间尚未配置累计模型调用额度。", code="workspace_quota_required")
    if limit is not None and _usage(conn, workspace) >= limit["credit_limit"]:
        raise ExecutionError("此工作空间的累计模型调用额度已用完。", code="workspace_quota_exceeded")


def reserve(conn, *, workspace, run_id, max_credits, require_workspace_quota):
    if run_id is not None:
        used = conn.execute("""
            SELECT COALESCE(sum(reserved_credits), 0) AS credits FROM orchpact_model_calls
            WHERE run_id=%s AND failure_code IS DISTINCT FROM 'model_request_rejected'
        """, (run_id,)).fetchone()["credits"]
        if used >= max_credits:
            raise ExecutionError("此实例的模型调用预算已用完。", code="budget_exceeded")
    reserve_workspace_credit(conn, workspace, required=require_workspace_quota)
    return 1 if run_id is not None else None


def quota(store, workspace, credits=None):
    if credits is not None and (type(credits) is not int or not 0 <= credits < 2**63):
        raise ValueError("累计额度须为非负整数。")
    with store.transaction() as conn:
        if not installed(conn):
            if credits is None:
                return {"credit_limit": None, "used_credits": _usage(conn, workspace)}
            conn.execute("SELECT pg_advisory_xact_lock(74835066181836)")
            conn.execute(SCHEMA)
        if credits is not None:
            conn.execute("""
                INSERT INTO orchpact_workspace_quotas (workspace_id, credit_limit) VALUES (%s,%s)
                ON CONFLICT (workspace_id) DO UPDATE SET credit_limit=EXCLUDED.credit_limit
            """, (workspace, credits))
        row = conn.execute("""
            SELECT credit_limit FROM orchpact_workspace_quotas WHERE workspace_id=%s FOR SHARE
        """, (workspace,)).fetchone()
        return {"credit_limit": row["credit_limit"] if row else None, "used_credits": _usage(conn, workspace)}
