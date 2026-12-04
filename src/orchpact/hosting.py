"""Workspace membership, revocable browser sessions, and provider quotas."""

from datetime import timedelta
from hashlib import sha256
import re
from secrets import token_urlsafe
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from .machine import ExecutionError


SCHEMA = """
CREATE TABLE IF NOT EXISTS orchpact_members (
    workspace_id text NOT NULL,
    principal_id text NOT NULL,
    role text NOT NULL CHECK (role IN ('reader', 'author', 'admin')),
    enabled boolean NOT NULL DEFAULT true,
    PRIMARY KEY (workspace_id, principal_id)
);
CREATE TABLE IF NOT EXISTS orchpact_browser_sessions (
    session_id uuid PRIMARY KEY,
    workspace_id text NOT NULL,
    principal_id text NOT NULL,
    surface text NOT NULL CHECK (surface IN ('author', 'app')),
    login_sha256 text UNIQUE,
    login_deadline timestamptz NOT NULL,
    browser_sha256 text UNIQUE,
    expires_at timestamptz,
    revoked_at timestamptz,
    FOREIGN KEY (workspace_id, principal_id) REFERENCES orchpact_members,
    CHECK ((login_sha256 IS NULL) <> (browser_sha256 IS NULL)),
    CHECK ((browser_sha256 IS NULL) = (expires_at IS NULL))
);
CREATE INDEX IF NOT EXISTS orchpact_browser_sessions_member
    ON orchpact_browser_sessions (workspace_id, principal_id) WHERE revoked_at IS NULL;
CREATE TABLE IF NOT EXISTS orchpact_workspace_quotas (
    workspace_id text PRIMARY KEY,
    credit_limit bigint NOT NULL CHECK (credit_limit >= 0)
);
CREATE INDEX IF NOT EXISTS orchpact_model_calls_workspace_usage
    ON orchpact_model_calls (workspace_id)
    WHERE failure_code IS DISTINCT FROM 'model_request_rejected';
"""

_WORKSPACE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
_PRINCIPAL = re.compile(r"[A-Za-z0-9][A-Za-z0-9.@_-]{0,127}")
_TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
MEMBER_ROLES = ("reader", "author", "admin")
SURFACES = ("author", "app")
SESSION_LIFETIME = timedelta(hours=12)
LOGIN_LIFETIME = timedelta(minutes=15)


def _validate_scope(workspace, principal=None):
    if not isinstance(workspace, str) or _WORKSPACE.fullmatch(workspace) is None:
        raise ValueError("需要有效的工作空间标识（最多 128 个字母、数字、点、下划线或短横线）。")
    if principal is not None and (not isinstance(principal, str) or _PRINCIPAL.fullmatch(principal) is None):
        raise ValueError("需要有效的稳定成员账号标识。")


def _digest(secret):
    return sha256(secret.encode("ascii")).hexdigest()


def _usable(surface, role):
    return role is not None and (surface == "app" or role in ("author", "admin"))


def _usage(conn, workspace):
    return conn.execute("""
        SELECT count(*) AS credits FROM orchpact_model_calls
        WHERE workspace_id=%s AND failure_code IS DISTINCT FROM 'model_request_rejected'
    """, (workspace,)).fetchone()["credits"]


def reserve_workspace_credit(conn, workspace, *, required):
    # The reservation is inserted in this same transaction. Counting under the quota lock
    # covers independent runs and author calls and keeps unknown effects reserved.
    limit = conn.execute("""
        SELECT credit_limit FROM orchpact_workspace_quotas WHERE workspace_id=%s FOR UPDATE
    """, (workspace,)).fetchone()
    if limit is None and required:
        raise ExecutionError("工作空间尚未配置累计模型调用额度。", code="workspace_quota_required")
    if limit is not None and _usage(conn, workspace) >= limit["credit_limit"]:
        raise ExecutionError("此工作空间的累计模型调用额度已用完。", code="workspace_quota_exceeded")


def https_origin(value):
    """An explicit reverse proxy origin, used for Host and Origin checks."""
    try:
        parsed = urlsplit(value)
        host, port = parsed.hostname, parsed.port
    except ValueError as error:
        raise ValueError("共享服务需要有效的 HTTPS 来源。") from error
    if (not host or not re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?", host)
            or port == 0):
        raise ValueError("共享服务需要有效的 HTTPS 主机名。")
    authority = host if port in (None, 443) else f"{host}:{port}"
    if value != f"https://{authority}":
        raise ValueError("共享服务来源须为 HTTPS，使用小写主机名且不含路径或末尾斜线。")
    return host, authority


class WorkspaceAccess:
    def __init__(self, store, workspace):
        _validate_scope(workspace)
        self.store, self.workspace = store, workspace

    def _revoke_member_sessions(self, conn, principal):
        conn.execute("""
            UPDATE orchpact_browser_sessions SET revoked_at=clock_timestamp()
            WHERE workspace_id=%s AND principal_id=%s AND revoked_at IS NULL
        """, (self.workspace, principal))

    def grant(self, principal, role):
        _validate_scope(self.workspace, principal)
        if role not in MEMBER_ROLES:
            raise ValueError("成员权限须为 reader、author 或 admin。")
        with self.store.transaction() as conn:
            changed = conn.execute("""
                INSERT INTO orchpact_members (workspace_id, principal_id, role) VALUES (%s,%s,%s)
                ON CONFLICT (workspace_id, principal_id) DO UPDATE SET role=EXCLUDED.role, enabled=true
                WHERE orchpact_members.role<>EXCLUDED.role OR NOT orchpact_members.enabled
            """, (self.workspace, principal, role)).rowcount
            if changed:
                self._revoke_member_sessions(conn, principal)

    def revoke(self, principal):
        _validate_scope(self.workspace, principal)
        with self.store.transaction() as conn:
            conn.execute("""
                UPDATE orchpact_members SET enabled=false WHERE workspace_id=%s AND principal_id=%s
            """, (self.workspace, principal))
            self._revoke_member_sessions(conn, principal)
            conn.execute("""
                DELETE FROM orchpact_role_grants WHERE workspace_id=%s AND actor_id=%s
            """, (self.workspace, "account:" + principal))

    def _role(self, conn, principal):
        # Hold this lock before mutating sessions so concurrent member revocation wins
        # against future login/issuance, including a role change followed by a regrant.
        row = conn.execute("""
            SELECT role FROM orchpact_members WHERE workspace_id=%s AND principal_id=%s AND enabled FOR SHARE
        """, (self.workspace, principal)).fetchone()
        return row["role"] if row else None

    def issue(self, principal, surface):
        _validate_scope(self.workspace, principal)
        if surface not in SURFACES:
            raise ValueError("会话用途须为 author 或 app。")
        session, code = uuid4(), token_urlsafe(32)
        with self.store.transaction() as conn:
            if not _usable(surface, self._role(conn, principal)):
                raise ValueError("此成员无权登录所选入口。")
            row = conn.execute("""
                INSERT INTO orchpact_browser_sessions
                    (session_id, workspace_id, principal_id, surface, login_sha256, login_deadline)
                VALUES (%s,%s,%s,%s,%s,clock_timestamp() + %s)
                RETURNING login_deadline
            """, (session, self.workspace, principal, surface, _digest(code), LOGIN_LIFETIME)).fetchone()
        return {"session_id": str(session), "code": code, "login_deadline": row["login_deadline"].isoformat()}

    def exchange(self, code, surface):
        if not isinstance(code, str) or not _TOKEN.fullmatch(code):
            return None
        browser, login = token_urlsafe(32), _digest(code)
        with self.store.transaction() as conn:
            row = conn.execute("""
                SELECT principal_id FROM orchpact_browser_sessions
                WHERE workspace_id=%s AND surface=%s AND login_sha256=%s
            """, (self.workspace, surface, login)).fetchone()
            if row is None or not _usable(surface, self._role(conn, row["principal_id"])):
                return None
            result = conn.execute("""
                UPDATE orchpact_browser_sessions
                SET browser_sha256=%s, expires_at=clock_timestamp() + %s, login_sha256=NULL
                WHERE workspace_id=%s AND surface=%s AND login_sha256=%s
                  AND revoked_at IS NULL AND login_deadline > clock_timestamp()
            """, (_digest(browser), SESSION_LIFETIME, self.workspace, surface, login))
            return browser if result.rowcount else None

    def identity(self, browser, surface):
        if not isinstance(browser, str) or not _TOKEN.fullmatch(browser):
            return None
        with self.store.transaction() as conn:
            row = conn.execute("""
                SELECT m.principal_id, m.role FROM orchpact_browser_sessions s
                JOIN orchpact_members m USING (workspace_id, principal_id)
                WHERE s.workspace_id=%s AND s.surface=%s AND s.browser_sha256=%s
                  AND m.enabled AND s.revoked_at IS NULL AND s.expires_at > clock_timestamp()
            """, (self.workspace, surface, _digest(browser))).fetchone()
        if row and _usable(surface, row["role"]):
            return "account:" + row["principal_id"], row["role"]

    def revoke_session(self, session_id):
        with self.store.transaction() as conn:
            return conn.execute("""
                UPDATE orchpact_browser_sessions SET revoked_at=clock_timestamp()
                WHERE workspace_id=%s AND session_id=%s AND revoked_at IS NULL
            """, (self.workspace, UUID(session_id))).rowcount == 1

    def revoke_all_sessions(self):
        with self.store.transaction() as conn:
            return conn.execute("""
                UPDATE orchpact_browser_sessions SET revoked_at=clock_timestamp()
                WHERE workspace_id=%s AND revoked_at IS NULL
            """, (self.workspace,)).rowcount

    def quota(self, credits=None):
        if credits is not None and (type(credits) is not int or not 0 <= credits < 2**63):
            raise ValueError("累计额度须为非负整数。")
        with self.store.transaction() as conn:
            if credits is not None:
                conn.execute("""
                    INSERT INTO orchpact_workspace_quotas (workspace_id, credit_limit) VALUES (%s,%s)
                    ON CONFLICT (workspace_id) DO UPDATE SET credit_limit=EXCLUDED.credit_limit
                """, (self.workspace, credits))
            row = conn.execute("""
                SELECT credit_limit FROM orchpact_workspace_quotas WHERE workspace_id=%s FOR SHARE
            """, (self.workspace,)).fetchone()
            return {"credit_limit": row["credit_limit"] if row else None, "used_credits": _usage(conn, self.workspace)}

    def ready(self):
        with self.store.transaction() as conn:
            return conn.execute("""
                SELECT 1 FROM orchpact_workspace_quotas WHERE workspace_id=%s
            """, (self.workspace,)).fetchone() is not None
