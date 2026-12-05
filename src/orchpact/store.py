"""PostgreSQL checkpoints, immutable previews and command receipts for the V1 executor."""

import re
from hashlib import sha256
from contextlib import contextmanager

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from .compiler import canonical_json
from .schema import IDENT


_ALL_RELEASES = object()

_SCHEMA = """
CREATE TABLE IF NOT EXISTS orchpact_workflow_libraries (
    workspace_id text NOT NULL,
    package text NOT NULL,
    digest text NOT NULL CHECK (digest COLLATE "C" ~ '^[0-9a-f]{64}$'),
    definition jsonb NOT NULL CHECK ((definition->'plugin'->>'id' = package) IS TRUE),
    PRIMARY KEY (workspace_id, package)
);

CREATE TABLE IF NOT EXISTS orchpact_reader_accounts (
    workspace_id text NOT NULL,
    reader_id text NOT NULL CHECK (reader_id COLLATE "C" ~ '^reader:[0-9a-f]{64}$'),
    principal_id text NOT NULL CHECK (principal_id COLLATE "C" ~ '^[A-Za-z0-9][A-Za-z0-9.@_-]{0,127}$'),
    PRIMARY KEY (workspace_id, reader_id)
);

CREATE TABLE IF NOT EXISTS orchpact_role_grants (
    workspace_id text NOT NULL,
    actor_id text NOT NULL,
    role text NOT NULL,
    PRIMARY KEY (workspace_id, actor_id, role)
);

CREATE TABLE IF NOT EXISTS orchpact_application_drafts (
    workspace_id text NOT NULL,
    app_id text NOT NULL,
    owner_id text NOT NULL,
    revision bigint NOT NULL DEFAULT 1 CHECK (revision > 0),
    definition jsonb NOT NULL,
    PRIMARY KEY (workspace_id, app_id),
    CHECK ((definition->'application'->>'id' = app_id) IS TRUE)
);

CREATE TABLE IF NOT EXISTS orchpact_text_models (
    workspace_id text NOT NULL,
    revision bigint NOT NULL CHECK (revision > 0),
    model_id uuid NOT NULL UNIQUE,
    endpoint text NOT NULL,
    model text NOT NULL,
    key_id uuid,
    PRIMARY KEY (workspace_id, revision)
);

CREATE TABLE IF NOT EXISTS orchpact_plugin_bindings (
    workspace_id text NOT NULL,
    alias text NOT NULL,
    plugin_id text NOT NULL,
    implementation_id text NOT NULL,
    manifest jsonb NOT NULL,
    PRIMARY KEY (workspace_id, alias),
    CHECK ((manifest->>'id' = plugin_id) IS TRUE)
);

CREATE TABLE IF NOT EXISTS orchpact_plugin_configurations (
    workspace_id text NOT NULL,
    alias text NOT NULL,
    implementation_id text NOT NULL,
    revision text NOT NULL CHECK (revision ~ '^[0-9a-f]{64}$'),
    configuration jsonb NOT NULL CHECK (jsonb_typeof(configuration) = 'object'),
    PRIMARY KEY (workspace_id, alias, implementation_id, revision)
);
ALTER TABLE orchpact_plugin_bindings ADD COLUMN IF NOT EXISTS configuration_revision text;

CREATE TABLE IF NOT EXISTS orchpact_releases (
    release_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    workspace_id text NOT NULL,
    app_id text NOT NULL,
    version integer NOT NULL CHECK (version > 0),
    program_sha256 text NOT NULL CHECK (program_sha256 ~ '^[0-9a-f]{64}$'),
    program jsonb NOT NULL,
    UNIQUE (workspace_id, app_id, version),
    UNIQUE (workspace_id, app_id, program_sha256),
    CHECK ((program->>'program_sha256' = program_sha256) IS TRUE),
    CHECK ((program->'application'->>'id' = app_id) IS TRUE)
);

-- A program may be published again with a different tested binding or view.
ALTER TABLE orchpact_releases ADD COLUMN IF NOT EXISTS binding_snapshot jsonb;
ALTER TABLE orchpact_releases ADD COLUMN IF NOT EXISTS presentation jsonb;
ALTER TABLE orchpact_releases ADD COLUMN IF NOT EXISTS snapshot_sha256 text;
DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_constraint WHERE conrelid='orchpact_releases'::regclass
                   AND conname='orchpact_new_release_has_bindings') THEN
        ALTER TABLE orchpact_releases ADD CONSTRAINT orchpact_new_release_has_bindings
            CHECK ((jsonb_typeof(binding_snapshot) = 'object') IS TRUE) NOT VALID;
    END IF;
END $$;
ALTER TABLE orchpact_releases DROP CONSTRAINT IF EXISTS orchpact_releases_workspace_id_app_id_program_sha256_key;
CREATE UNIQUE INDEX IF NOT EXISTS orchpact_release_snapshot_identity
    ON orchpact_releases (workspace_id, app_id, snapshot_sha256);

CREATE TABLE IF NOT EXISTS orchpact_runs (
    run_id uuid PRIMARY KEY,
    workspace_id text NOT NULL,
    owner_id text NOT NULL,
    program jsonb NOT NULL,
    bindings jsonb NOT NULL,
    inputs jsonb NOT NULL,
    state jsonb NOT NULL,
    UNIQUE (run_id, owner_id),
    CHECK (state ? 'inputs' AND state->'inputs' = inputs)
);

ALTER TABLE orchpact_runs ADD COLUMN IF NOT EXISTS release_id bigint REFERENCES orchpact_releases;
ALTER TABLE orchpact_runs ADD COLUMN IF NOT EXISTS trial_source jsonb
    CHECK (trial_source IS NULL OR (release_id IS NULL AND
           (trial_source->'application'->>'id' = program->'application'->>'id') IS TRUE));
-- Set the default separately so existing trials keep their unknown start time.
ALTER TABLE orchpact_runs ADD COLUMN IF NOT EXISTS started_at timestamptz;
ALTER TABLE orchpact_runs ALTER COLUMN started_at SET DEFAULT clock_timestamp();
CREATE INDEX IF NOT EXISTS orchpact_trial_history_order
    ON orchpact_runs (workspace_id, owner_id, (program->'application'->>'id'),
                      started_at DESC NULLS LAST, run_id DESC)
    WHERE release_id IS NULL;

CREATE TABLE IF NOT EXISTS orchpact_waits (
    run_id uuid NOT NULL REFERENCES orchpact_runs,
    wait_id uuid NOT NULL,
    candidate_id uuid NOT NULL,
    source_revision jsonb NOT NULL,
    payload_sha256 text NOT NULL CHECK (payload_sha256 ~ '^[0-9a-f]{64}$'),
    form text NOT NULL,
    candidate jsonb NOT NULL,
    closed boolean NOT NULL DEFAULT false,
    event_id uuid,
    event jsonb,
    PRIMARY KEY (run_id, wait_id),
    UNIQUE (run_id, candidate_id),
    UNIQUE (run_id, event_id),
    UNIQUE (run_id, wait_id, candidate_id, event_id),
    CHECK (candidate ? 'candidate_id' AND candidate->>'candidate_id' = candidate_id::text),
    CHECK ((candidate->'source'->'revision_id' = source_revision) IS TRUE),
    CHECK ((closed AND event_id IS NOT NULL AND event IS NOT NULL) OR
           (NOT closed AND event_id IS NULL AND event IS NULL))
);
CREATE UNIQUE INDEX IF NOT EXISTS orchpact_one_open_wait
    ON orchpact_waits (run_id) WHERE NOT closed;
ALTER TABLE orchpact_waits ADD COLUMN IF NOT EXISTS interaction jsonb;
ALTER TABLE orchpact_waits ADD COLUMN IF NOT EXISTS task jsonb;
ALTER TABLE orchpact_waits ADD COLUMN IF NOT EXISTS consumed_by text
    GENERATED ALWAYS AS (event->>'actor_id') STORED;
CREATE UNIQUE INDEX IF NOT EXISTS orchpact_wait_actor_event
    ON orchpact_waits (run_id, event_id, consumed_by);
CREATE INDEX IF NOT EXISTS orchpact_reviewer_waits ON orchpact_waits ((interaction->>'role'), run_id)
    WHERE NOT closed AND interaction->>'actor' = 'reviewer';

CREATE TABLE IF NOT EXISTS orchpact_acceptances (
    run_id uuid NOT NULL,
    wait_id uuid NOT NULL,
    candidate_id uuid NOT NULL,
    event_id uuid NOT NULL,
    actor_id text NOT NULL,
    policy text NOT NULL,
    PRIMARY KEY (run_id, wait_id),
    UNIQUE (run_id, candidate_id),
    FOREIGN KEY (run_id, wait_id, candidate_id, event_id)
        REFERENCES orchpact_waits (run_id, wait_id, candidate_id, event_id)
);

CREATE TABLE IF NOT EXISTS orchpact_receipts (
    run_id uuid NOT NULL,
    actor_id text NOT NULL,
    request_key text NOT NULL,
    fingerprint text NOT NULL CHECK (fingerprint ~ '^[0-9a-f]{64}$'),
    response jsonb NOT NULL,
    PRIMARY KEY (run_id, actor_id, request_key)
);

-- Tie every new receipt and acceptance to the actual actor of the immutable closed wait.
-- Old receipts predate event_id; their owner-only constraint was checked when they were inserted.
ALTER TABLE orchpact_receipts ADD COLUMN IF NOT EXISTS event_id uuid;
ALTER TABLE orchpact_receipts DROP CONSTRAINT IF EXISTS orchpact_receipts_run_id_actor_id_fkey;
ALTER TABLE orchpact_acceptances DROP CONSTRAINT IF EXISTS orchpact_acceptances_run_id_actor_id_fkey;
DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_constraint WHERE conrelid='orchpact_receipts'::regclass
                   AND conname='orchpact_receipt_bound_event') THEN
        ALTER TABLE orchpact_receipts ADD CONSTRAINT orchpact_receipt_bound_event
            FOREIGN KEY (run_id, event_id, actor_id) REFERENCES orchpact_waits(run_id, event_id, consumed_by);
        ALTER TABLE orchpact_receipts ADD CONSTRAINT orchpact_new_receipt_has_event
            CHECK (event_id IS NOT NULL) NOT VALID;
        ALTER TABLE orchpact_receipts ADD CONSTRAINT orchpact_receipt_run
            FOREIGN KEY (run_id) REFERENCES orchpact_runs;
        ALTER TABLE orchpact_acceptances ADD CONSTRAINT orchpact_acceptance_bound_actor
            FOREIGN KEY (run_id, event_id, actor_id) REFERENCES orchpact_waits(run_id, event_id, consumed_by);
    END IF;
END $$;

CREATE OR REPLACE FUNCTION orchpact_refuse_update() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'immutable Orchpact record: %', TG_TABLE_NAME;
END
$$;
CREATE OR REPLACE TRIGGER orchpact_frozen_plugin_configuration BEFORE UPDATE OR DELETE ON orchpact_plugin_configurations
    FOR EACH ROW EXECUTE FUNCTION orchpact_refuse_update();
CREATE OR REPLACE TRIGGER orchpact_frozen_workflow_library BEFORE UPDATE OR DELETE ON orchpact_workflow_libraries
    FOR EACH ROW EXECUTE FUNCTION orchpact_refuse_update();
CREATE OR REPLACE TRIGGER orchpact_frozen_text_model BEFORE UPDATE OR DELETE ON orchpact_text_models
    FOR EACH ROW EXECUTE FUNCTION orchpact_refuse_update();
CREATE OR REPLACE TRIGGER orchpact_frozen_reader_account BEFORE UPDATE OR DELETE ON orchpact_reader_accounts
    FOR EACH ROW EXECUTE FUNCTION orchpact_refuse_update();
CREATE OR REPLACE TRIGGER orchpact_frozen_release BEFORE UPDATE OR DELETE ON orchpact_releases
    FOR EACH ROW EXECUTE FUNCTION orchpact_refuse_update();
CREATE OR REPLACE FUNCTION orchpact_check_run_release() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM orchpact_releases p WHERE p.release_id = NEW.release_id
        AND p.workspace_id = NEW.workspace_id AND p.program = NEW.program
        AND EXISTS (
            SELECT FROM jsonb_array_elements(p.program->'partitions'->(p.program->'application'->>'entry')) part
            WHERE NEW.inputs @> (part->'inputs')
            AND NEW.bindings ?& ARRAY(SELECT jsonb_array_elements_text(part->'required_resources'))
            AND NOT EXISTS (SELECT FROM jsonb_object_keys(NEW.bindings) AS key
                            WHERE NOT ((part->'required_resources') ? key))
        )
        AND NOT EXISTS (
            SELECT FROM jsonb_each(NEW.bindings) AS pin
            WHERE (p.binding_snapshot -> pin.key) IS DISTINCT FROM pin.value)
    ) THEN
        RAISE EXCEPTION 'run does not match its published workflow';
    END IF;
    RETURN NEW;
END
$$;
CREATE OR REPLACE TRIGGER orchpact_published_run BEFORE INSERT ON orchpact_runs
    FOR EACH ROW WHEN (NEW.release_id IS NOT NULL) EXECUTE FUNCTION orchpact_check_run_release();
CREATE OR REPLACE TRIGGER orchpact_frozen_run BEFORE UPDATE OF
    run_id, workspace_id, owner_id, program, trial_source, bindings, inputs, release_id, started_at ON orchpact_runs
    FOR EACH ROW EXECUTE FUNCTION orchpact_refuse_update();
CREATE OR REPLACE TRIGGER orchpact_frozen_preview BEFORE UPDATE OF
    run_id, wait_id, candidate_id, source_revision, payload_sha256, form, candidate, interaction, task ON orchpact_waits
    FOR EACH ROW EXECUTE FUNCTION orchpact_refuse_update();
CREATE OR REPLACE TRIGGER orchpact_consumed_wait BEFORE UPDATE ON orchpact_waits
    FOR EACH ROW WHEN (OLD.closed) EXECUTE FUNCTION orchpact_refuse_update();
CREATE OR REPLACE TRIGGER orchpact_frozen_acceptance BEFORE UPDATE ON orchpact_acceptances
    FOR EACH ROW EXECUTE FUNCTION orchpact_refuse_update();
CREATE OR REPLACE TRIGGER orchpact_frozen_receipt BEFORE UPDATE ON orchpact_receipts
    FOR EACH ROW EXECUTE FUNCTION orchpact_refuse_update();
"""


class StoreInvariantError(ValueError):
    """The proposed transition differs from its persisted input."""


class PostgresStore:
    """A transaction owns one connection; take the run lock before acting on a wait."""

    def __init__(self, dsn: str, *, require_model_quota=False):
        self._dsn = dsn
        self.require_model_quota = require_model_quota

    @contextmanager
    def transaction(self):
        with psycopg.connect(self._dsn, row_factory=dict_row) as conn:
            # Each statement sees the winning command's writes after the run lock releases.
            conn.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
            yield conn

    def registered_application(self, workspace_id, app_id):
        # Readers may discover a version by its link. Draft content stays on the author origin.
        with self.transaction() as conn:
            return conn.execute("""
                SELECT 1 FROM orchpact_application_drafts WHERE workspace_id=%s AND app_id=%s
            """, (workspace_id, app_id)).fetchone() is not None

    def failed_start_inputs(self, *, workspace_id, actor_id, app_id, program_sha256, request_keys):
        """Recover this editor's form after a definite failed trial, without invoking a resource."""
        with self.transaction() as conn:
            row = conn.execute("""
                SELECT r.inputs, s.request_key
                FROM orchpact_start_commands s JOIN orchpact_runs r USING (run_id, workspace_id, owner_id)
                WHERE s.workspace_id=%s AND s.owner_id=%s AND s.request_key=ANY(%s::text[])
                  AND r.release_id IS NULL AND r.program->'application'->>'id'=%s
                  AND r.program->>'program_sha256'=%s AND s.response IS NULL
                  AND EXISTS (SELECT 1 FROM orchpact_model_calls c WHERE c.run_id=s.run_id
                              AND c.purpose='runtime' AND c.boundary=s.run_id::text || ':start'
                              AND c.failure_code='model_response_invalid')
                ORDER BY array_position(%s::text[], s.request_key) LIMIT 1
            """, (workspace_id, actor_id, request_keys, app_id, program_sha256, request_keys)).fetchone()
        return row if row else {"inputs": None, "request_key": None}

    def install(self):
        with self.transaction() as conn:
            conn.execute("SELECT pg_advisory_xact_lock(74835066181836)")
            conn.execute(_SCHEMA)
            from .model_calls import MODEL_CALLS_SCHEMA
            from .trial_traces import SCHEMA as TRIAL_TRACE_SCHEMA
            from .hosting import SCHEMA as HOSTING_SCHEMA
            conn.execute(MODEL_CALLS_SCHEMA)
            conn.execute(TRIAL_TRACE_SCHEMA)
            conn.execute(HOSTING_SCHEMA)
            if self.require_model_quota:
                from .legacy_metering import policy
                conn.execute(policy().SCHEMA)

    def lock_text_model(self, conn, workspace_id):
        conn.execute("SELECT pg_advisory_xact_lock(hashtext('orchpact.text-model'), hashtext(%s))", (workspace_id,))

    def link_identity(self, workspace_id, reader_id, principal_id):
        """Register a verified browser for a stable person. Only trusted host administration calls this."""
        if not isinstance(workspace_id, str) or not workspace_id.strip() or "\0" in workspace_id or len(workspace_id.encode()) > 512:
            raise ValueError("需要有效的工作空间标识。")
        if not isinstance(reader_id, str) or re.fullmatch(r"reader:[0-9a-f]{64}", reader_id) is None:
            raise ValueError("浏览器标识须为 reader: 加 64 位小写十六进制。")
        if not isinstance(principal_id, str) or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.@_-]{0,127}", principal_id) is None:
            raise ValueError("需要稳定人员账号标识（1 至 128 个字符，首位为字母或数字，其余允许字母、数字、点、@、下划线或短横线）。")
        with self.transaction() as conn:
            conn.execute("""
                INSERT INTO orchpact_reader_accounts(workspace_id, reader_id, principal_id)
                VALUES (%s,%s,%s) ON CONFLICT DO NOTHING
            """, (workspace_id, reader_id, principal_id))
            # A concurrent registration may have won. A fresh READ COMMITTED statement
            # observes the winner; the database forbids changing or deleting this mapping.
            row = conn.execute("SELECT principal_id FROM orchpact_reader_accounts WHERE workspace_id=%s AND reader_id=%s",
                               (workspace_id, reader_id)).fetchone()
            if row["principal_id"] != principal_id:
                raise ValueError("这个浏览器已登记到其他工作空间人员账号。")
        return "account:" + principal_id

    def resolve_identity(self, workspace_id, reader_id):
        with self.transaction() as conn:
            row = conn.execute("SELECT principal_id FROM orchpact_reader_accounts WHERE workspace_id=%s AND reader_id=%s",
                               (workspace_id, reader_id)).fetchone()
        return "account:" + row["principal_id"] if row else None

    def grant_role(self, workspace_id, actor_id, role):
        """Called by a trusted host administrator for an authenticated principal."""
        if (not all(isinstance(v, str) and v.strip() and "\0" not in v and len(v.encode()) <= 512
                    for v in (workspace_id, actor_id, role))
                or actor_id.startswith("reader:") or not re.fullmatch(IDENT, role)):
            raise ValueError("需要工作空间、真实身份和有效角色名称。")
        with self.transaction() as conn:
            return conn.execute("""
                INSERT INTO orchpact_role_grants(workspace_id, actor_id, role) VALUES (%s,%s,%s)
                ON CONFLICT DO NOTHING
            """, (workspace_id, actor_id, role)).rowcount == 1

    def revoke_role(self, workspace_id, actor_id, role):
        with self.transaction() as conn:
            return conn.execute("""
                DELETE FROM orchpact_role_grants WHERE workspace_id=%s AND actor_id=%s AND role=%s
            """, (workspace_id, actor_id, role)).rowcount == 1

    def has_role(self, conn, workspace_id, actor_id, role):
        # Membership must stay valid to the end of the read/transition transaction.
        return conn.execute("""
            SELECT 1 FROM orchpact_role_grants WHERE workspace_id=%s AND actor_id=%s AND role=%s FOR KEY SHARE
        """, (workspace_id, actor_id, role)).fetchone() is not None

    def reviewer_inbox(self, conn, workspace, actor, app, version):
        return conn.execute("""
            SELECT r.run_id::text, w.interaction->>'label' AS label, g.role,
                   jsonb_build_object('instance_id',r.run_id,'wait_id',w.wait_id,'candidate_id',w.candidate_id,
                       'source_revision',w.source_revision,'payload_sha256',w.payload_sha256) AS binding
            FROM orchpact_role_grants g
            JOIN orchpact_runs r ON r.workspace_id=g.workspace_id AND r.owner_id<>g.actor_id
            JOIN orchpact_releases p ON p.release_id=r.release_id
            JOIN orchpact_waits w ON w.run_id=r.run_id AND NOT w.closed
                AND w.interaction->>'actor'='reviewer' AND w.interaction->>'role'=g.role
            WHERE g.workspace_id=%s AND g.actor_id=%s AND p.app_id=%s AND p.version=%s
            ORDER BY r.started_at, r.run_id
        """, (workspace, actor, app, version)).fetchall()

    def text_model(self, conn, workspace_id, model_id=None):
        sql = "SELECT model_id, revision, endpoint, model, key_id FROM orchpact_text_models WHERE workspace_id = %s"
        if model_id is not None:
            return conn.execute(sql + " AND model_id = %s", (workspace_id, model_id)).fetchone()
        return conn.execute(sql + " ORDER BY revision DESC LIMIT 1", (workspace_id,)).fetchone()

    def add_text_model(self, conn, workspace_id, revision, model_id, endpoint, model, key_id):
        return conn.execute("""
            INSERT INTO orchpact_text_models (workspace_id, revision, model_id, endpoint, model, key_id)
            VALUES (%s, %s, %s, %s, %s, %s)
            RETURNING model_id, revision, endpoint, model, key_id
        """, (workspace_id, revision, model_id, endpoint, model, key_id)).fetchone()

    def plugin_bindings(self, conn, workspace_id, *, aliases=None, lock=False):
        sql = """SELECT alias, plugin_id, implementation_id, manifest, configuration_revision FROM orchpact_plugin_bindings
                 WHERE workspace_id = %s"""
        params = [workspace_id]
        if aliases is not None:
            sql += " AND alias = ANY(%s)"
            params.append(list(aliases))
        sql += " ORDER BY alias"
        if lock:
            sql += " FOR SHARE"
        return {row["alias"]: row for row in conn.execute(sql, params).fetchall()}

    def bind_plugin(self, conn, workspace_id, alias, plugin, *, revision=None, configuration=None):
        if revision is not None:
            conn.execute("""
                INSERT INTO orchpact_plugin_configurations
                    (workspace_id, alias, implementation_id, revision, configuration)
                VALUES (%s, %s, %s, %s, %s) ON CONFLICT DO NOTHING
            """, (workspace_id, alias, plugin.binding.implementation_id, revision, Jsonb(configuration)))
        conn.execute("""
            INSERT INTO orchpact_plugin_bindings
                (workspace_id, alias, plugin_id, implementation_id, manifest, configuration_revision)
            VALUES (%s, %s, %s, %s, %s, %s)
            ON CONFLICT (workspace_id, alias) DO UPDATE SET
                plugin_id = EXCLUDED.plugin_id, implementation_id = EXCLUDED.implementation_id,
                manifest = EXCLUDED.manifest, configuration_revision = EXCLUDED.configuration_revision
        """, (workspace_id, alias, plugin.manifest["id"], plugin.binding.implementation_id,
              Jsonb(plugin.manifest), revision))

    def plugin_configuration(self, conn, workspace_id, alias, implementation_id, revision):
        row = conn.execute("""
            SELECT configuration FROM orchpact_plugin_configurations
                WHERE workspace_id=%s AND alias=%s AND implementation_id=%s AND revision=%s
        """, (workspace_id, alias, implementation_id, revision)).fetchone()
        return row["configuration"] if row else None

    def unbind_plugin(self, conn, workspace_id, alias):
        return conn.execute("DELETE FROM orchpact_plugin_bindings WHERE workspace_id = %s AND alias = %s",
                            (workspace_id, alias)).rowcount == 1

    def publish(self, conn, workspace_id, program, *, bindings, presentation=None):
        if not isinstance(bindings, dict):
            raise StoreInvariantError("A new release requires an explicit binding snapshot.")
        app_id = program["application"]["id"]
        digest = program["program_sha256"]
        snapshot_hash = sha256(canonical_json([digest, bindings, presentation]).encode("utf-8")).hexdigest()
        # Serialize assignments per application, including a simultaneous first publication.
        conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s), hashtext(%s))", (workspace_id, app_id))
        existing = conn.execute("""
            SELECT app_id, version, program_sha256 FROM orchpact_releases
            WHERE workspace_id = %s AND app_id = %s AND snapshot_sha256 = %s
        """, (workspace_id, app_id, snapshot_hash)).fetchone()
        if existing:
            return existing
        return conn.execute("""
            INSERT INTO orchpact_releases (workspace_id, app_id, version, program_sha256, program,
                                           binding_snapshot, presentation, snapshot_sha256)
            SELECT %s, %s, COALESCE(MAX(version), 0) + 1, %s, %s, %s, %s, %s FROM orchpact_releases
            WHERE workspace_id = %s AND app_id = %s
            RETURNING app_id, version, program_sha256
        """, (workspace_id, app_id, digest, Jsonb(program),
              Jsonb(bindings), Jsonb(presentation) if presentation is not None else None,
              snapshot_hash, workspace_id, app_id)).fetchone()

    def releases(self, conn, workspace_id, app_id):
        return conn.execute("""
            SELECT app_id, version, program_sha256 FROM orchpact_releases
            WHERE workspace_id = %s AND app_id = %s ORDER BY version DESC
        """, (workspace_id, app_id)).fetchall()

    def get_release(self, conn, workspace_id, app_id, version):
        return conn.execute("""
            SELECT release_id, app_id, version, program_sha256, program, binding_snapshot, presentation FROM orchpact_releases
            WHERE workspace_id = %s AND app_id = %s AND version = %s
        """, (workspace_id, app_id, version)).fetchone()

    def create_run(self, conn, run_id, workspace_id, owner_id, program, bindings, state, *, release_id=None, source=None):
        conn.execute("""
            INSERT INTO orchpact_runs (run_id, workspace_id, owner_id, program, bindings, inputs, state, release_id, trial_source)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
        """, (run_id, workspace_id, owner_id, Jsonb(program), Jsonb(bindings),
              Jsonb(state["inputs"]), Jsonb(state), release_id, Jsonb(source) if source is not None else None))

    def get_run(self, conn, workspace_id, run_id, *, lock=False, owner_id=None, release=_ALL_RELEASES):
        sql = """
            SELECT run_id::text, workspace_id, owner_id, program, bindings, inputs, state
            FROM orchpact_runs WHERE workspace_id = %s AND run_id = %s
        """
        params = [workspace_id, run_id]
        if owner_id is not None:
            sql += " AND owner_id = %s"
            params.append(owner_id)
        if release is None:  # Canvas preview and standalone executor.
            sql += " AND release_id IS NULL"
        elif release is not _ALL_RELEASES:
            app_id, version = release
            sql += """ AND release_id = (SELECT release_id FROM orchpact_releases
                                         WHERE workspace_id = %s AND app_id = %s AND version = %s)"""
            params.extend((workspace_id, app_id, version))
        if lock == "share":
            sql += " FOR SHARE"
        elif lock:
            sql += " FOR NO KEY UPDATE"
        return conn.execute(sql, params).fetchone()

    def save_state(self, conn, run_id, state):
        updated = conn.execute("UPDATE orchpact_runs SET state = %s WHERE run_id = %s",
                               (Jsonb(state), run_id))
        if updated.rowcount != 1:
            raise StoreInvariantError("Checkpoint does not identify an existing instance.")

    def open_wait(self, conn, run_id, wait):
        binding = wait["binding"]
        if binding["instance_id"] != run_id:
            raise StoreInvariantError("The preview belongs to another instance.")
        conn.execute("""
            INSERT INTO orchpact_waits
                (run_id, wait_id, candidate_id, source_revision, payload_sha256, form, candidate, interaction, task)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
        """, (run_id, binding["wait_id"], binding["candidate_id"], Jsonb(binding["source_revision"]),
              binding["payload_sha256"], wait["form"], Jsonb(wait["candidate"]),
              Jsonb(wait["interaction"]) if "interaction" in wait else None,
              Jsonb(wait["task"]) if "task" in wait else None))

    def get_open_wait(self, conn, run_id):
        row = conn.execute("""
            SELECT run_id::text AS instance_id, wait_id::text, candidate_id::text,
                   source_revision, payload_sha256, form, candidate, interaction, task
            FROM orchpact_waits WHERE run_id = %s AND NOT closed
        """, (run_id,)).fetchone()
        if row is None:
            return None
        form = row.pop("form")
        candidate = row.pop("candidate")
        interaction = row.pop("interaction")
        task = row.pop("task")
        wait = {"binding": row, "form": form, "candidate": candidate}
        if interaction is not None:
            wait["interaction"] = interaction
        if task is not None:
            wait["task"] = task
        return wait

    def close_wait(self, conn, run_id, binding, validated_action, *, event_id):
        if binding["instance_id"] != run_id or validated_action.binding != binding:
            raise StoreInvariantError("The authorized action identifies a different preview.")
        event = {"action": validated_action.kind, "actor_id": validated_action.actor_id,
                 "channel": validated_action.channel, "fields": dict(validated_action.fields)}
        updated = conn.execute("""
            UPDATE orchpact_waits w SET closed = true, event_id = %s, event = %s
            FROM orchpact_runs r
            WHERE w.run_id = %s AND w.wait_id = %s AND w.candidate_id = %s
              AND w.source_revision = %s AND w.payload_sha256 = %s AND NOT w.closed
              AND r.run_id = w.run_id
              AND (w.interaction IS NULL OR (w.interaction->'actions') ? %s)
              AND ((COALESCE(w.interaction->>'actor','owner')='owner' AND r.owner_id=%s)
                   OR (w.interaction->>'actor'='reviewer' AND r.owner_id<>%s AND r.release_id IS NOT NULL
                       AND EXISTS (SELECT FROM orchpact_role_grants g WHERE g.workspace_id=r.workspace_id
                                   AND g.actor_id=%s AND g.role=w.interaction->>'role')))
        """, (event_id, Jsonb(event), run_id, binding["wait_id"], binding["candidate_id"],
              Jsonb(binding["source_revision"]), binding["payload_sha256"], validated_action.kind,
              validated_action.actor_id, validated_action.actor_id, validated_action.actor_id))
        if updated.rowcount != 1:
            raise StoreInvariantError("The bound wait is no longer open for this actor.")

    def record_acceptance(self, conn, run_id, result):
        binding = result["binding"]
        if binding["instance_id"] != run_id:
            raise StoreInvariantError("Acceptance belongs to another instance.")
        accepted = conn.execute("""
            INSERT INTO orchpact_acceptances (run_id, wait_id, candidate_id, event_id, actor_id, policy)
            SELECT w.run_id, w.wait_id, w.candidate_id, w.event_id, w.consumed_by, %s
            FROM orchpact_waits w JOIN orchpact_runs r ON r.run_id = w.run_id
            WHERE w.run_id = %s AND w.wait_id = %s AND w.candidate_id = %s
              AND w.source_revision = %s AND w.payload_sha256 = %s AND w.candidate = %s
              AND w.closed AND w.event_id = %s AND w.consumed_by=%s AND w.event->>'channel' = 'explicit_confirmation'
              AND r.program->'policies'->(%s::text)->>'actor' = CASE
                  WHEN w.interaction->>'actor'='reviewer' AND w.consumed_by<>r.owner_id THEN 'workspace.reviewer'
                  WHEN COALESCE(w.interaction->>'actor','owner')='owner' AND w.consumed_by=r.owner_id THEN 'instance.owner'
              END
              AND r.program->'policies'->(%s::text)->>'event' = w.form || '.' || (w.event->>'action')
        """, (result["policy"], run_id, binding["wait_id"], binding["candidate_id"],
              Jsonb(binding["source_revision"]), binding["payload_sha256"], Jsonb(result["candidate"]),
              result["event_id"], result["actor_id"], result["policy"], result["policy"]))
        if accepted.rowcount != 1:
            raise StoreInvariantError("Acceptance does not match the persisted candidate and confirmation.")

    def get_receipt(self, conn, run_id, actor_id, key):
        return conn.execute("""
            SELECT p.fingerprint, p.response, w.interaction FROM orchpact_receipts p
            LEFT JOIN orchpact_waits w ON (p.run_id, p.event_id)=(w.run_id, w.event_id)
            WHERE p.run_id = %s AND p.actor_id = %s AND p.request_key = %s
        """, (run_id, actor_id, key)).fetchone()

    def put_receipt(self, conn, run_id, actor_id, key, fingerprint, response, *, event_id):
        conn.execute("""
            INSERT INTO orchpact_receipts (run_id, actor_id, request_key, fingerprint, response, event_id)
            VALUES (%s, %s, %s, %s, %s, %s)
        """, (run_id, actor_id, key, fingerprint, Jsonb(response), event_id))
