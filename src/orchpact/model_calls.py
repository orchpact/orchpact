"""Durable dispatch and recovery of workspace-provider calls, independent of interpreter rollback."""

from dataclasses import dataclass, replace
from hashlib import sha256
import json
from uuid import UUID, uuid4

from psycopg.types.json import Jsonb

from .bindings import EffectContext, ExternalTextBinding
from .compiler import canonical_json
from .machine import ExecutionError, _check_value
from .trial_traces import RemoteExchange
from .schema import model_resource
from .workspace_models import ModelError, ModelRequestRejected, ModelResponseInvalid


MODEL_CALLS_SCHEMA = """
CREATE TABLE IF NOT EXISTS orchpact_start_commands (
    workspace_id text NOT NULL,
    owner_id text NOT NULL,
    request_key text NOT NULL,
    fingerprint text NOT NULL,
    run_id uuid NOT NULL UNIQUE,
    response jsonb,
    PRIMARY KEY (workspace_id, owner_id, request_key),
    FOREIGN KEY (run_id, owner_id) REFERENCES orchpact_runs (run_id, owner_id)
);
CREATE TABLE IF NOT EXISTS orchpact_model_calls (
    call_id uuid PRIMARY KEY,
    workspace_id text NOT NULL,
    owner_id text NOT NULL,
    purpose text NOT NULL CHECK (purpose IN ('author', 'runtime')),
    boundary text NOT NULL,
    location text NOT NULL,
    run_id uuid,
    command_fingerprint text NOT NULL,
    input_fingerprint text NOT NULL,
    implementation_id text NOT NULL,
    reserved_credits integer,
    result jsonb,
    failure_code text CHECK (failure_code IN ('model_request_rejected', 'model_response_invalid')),
    provider_receipt text,
    completed boolean NOT NULL DEFAULT false,
    UNIQUE (workspace_id, owner_id, purpose, boundary, location),
    FOREIGN KEY (run_id, owner_id) REFERENCES orchpact_runs (run_id, owner_id),
    CONSTRAINT orchpact_call_scope CHECK (
        (purpose = 'author' AND run_id IS NULL AND reserved_credits IS NULL)
        OR (purpose = 'runtime' AND run_id IS NOT NULL AND (reserved_credits IS NULL OR reserved_credits = 1))),
    CHECK (completed = (result IS NOT NULL)),
    CHECK (failure_code IS NULL OR completed AND jsonb_typeof(result) = 'string'),
    CHECK (provider_receipt IS NULL OR completed AND failure_code IS NULL)
);
-- The original V1 check required even an unmetered runtime request to reserve
-- one credit. Relax that exact check in place, retaining every immutable receipt.
DO $$
DECLARE old_scope name;
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='orchpact_model_calls'::regclass
                   AND conname='orchpact_call_scope') THEN
        SELECT conname INTO STRICT old_scope FROM pg_constraint
        WHERE conrelid='orchpact_model_calls'::regclass AND contype='c'
          AND pg_get_constraintdef(oid) LIKE '%reserved_credits IS NOT NULL%';
        EXECUTE format('ALTER TABLE orchpact_model_calls DROP CONSTRAINT %I', old_scope);
        ALTER TABLE orchpact_model_calls ADD CONSTRAINT orchpact_call_scope CHECK (
            (purpose = 'author' AND run_id IS NULL AND reserved_credits IS NULL)
            OR (purpose = 'runtime' AND run_id IS NOT NULL AND (reserved_credits IS NULL OR reserved_credits = 1)));
    END IF;
END
$$;
ALTER TABLE orchpact_model_calls ADD COLUMN IF NOT EXISTS verified_failure jsonb
    CHECK (verified_failure IS NULL OR (
        completed AND failure_code IS NOT NULL AND provider_receipt IS NULL
        AND jsonb_typeof(verified_failure) = 'object'
        AND COALESCE(verified_failure->>'outcome', '') IN ('not-executed', 'rejected', 'invalid-response')
        AND COALESCE(verified_failure->>'receipt', '') <> ''
        AND failure_code = CASE verified_failure->>'outcome'
            WHEN 'invalid-response' THEN 'model_response_invalid'
            ELSE 'model_request_rejected'
        END
    ));
ALTER TABLE orchpact_model_calls ADD COLUMN IF NOT EXISTS action_key_fingerprint text;
ALTER TABLE orchpact_model_calls ADD COLUMN IF NOT EXISTS retry_of uuid REFERENCES orchpact_model_calls (call_id);
CREATE OR REPLACE FUNCTION orchpact_check_command_workspace() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM orchpact_runs r WHERE r.run_id=NEW.run_id
                   AND r.workspace_id=NEW.workspace_id AND r.owner_id=NEW.owner_id) THEN
        RAISE EXCEPTION 'command does not match the original workspace and owner';
    END IF;
    RETURN NEW;
END
$$;
CREATE OR REPLACE TRIGGER orchpact_check_start_workspace BEFORE INSERT ON orchpact_start_commands
    FOR EACH ROW EXECUTE FUNCTION orchpact_check_command_workspace();
CREATE OR REPLACE TRIGGER orchpact_check_call_workspace BEFORE INSERT ON orchpact_model_calls
    FOR EACH ROW WHEN (NEW.run_id IS NOT NULL) EXECUTE FUNCTION orchpact_check_command_workspace();
CREATE INDEX IF NOT EXISTS orchpact_model_calls_run ON orchpact_model_calls (run_id) WHERE run_id IS NOT NULL;
CREATE OR REPLACE TRIGGER orchpact_frozen_call_fields BEFORE UPDATE OF
    call_id, workspace_id, owner_id, purpose, boundary, location, run_id, command_fingerprint,
    input_fingerprint, implementation_id, reserved_credits, action_key_fingerprint, retry_of ON orchpact_model_calls
    FOR EACH ROW EXECUTE FUNCTION orchpact_refuse_update();
CREATE OR REPLACE TRIGGER orchpact_frozen_call_result BEFORE UPDATE ON orchpact_model_calls
    FOR EACH ROW WHEN (OLD.completed) EXECUTE FUNCTION orchpact_refuse_update();
CREATE OR REPLACE TRIGGER orchpact_keep_call BEFORE DELETE ON orchpact_model_calls
    FOR EACH ROW EXECUTE FUNCTION orchpact_refuse_update();
CREATE OR REPLACE TRIGGER orchpact_frozen_start_identity BEFORE UPDATE OF
    run_id, workspace_id, owner_id, request_key, fingerprint ON orchpact_start_commands
    FOR EACH ROW EXECUTE FUNCTION orchpact_refuse_update();
CREATE OR REPLACE TRIGGER orchpact_frozen_start_result BEFORE UPDATE ON orchpact_start_commands
    FOR EACH ROW WHEN (OLD.response IS NOT NULL) EXECUTE FUNCTION orchpact_refuse_update();
CREATE OR REPLACE TRIGGER orchpact_keep_start BEFORE DELETE ON orchpact_start_commands
    FOR EACH ROW EXECUTE FUNCTION orchpact_refuse_update();
"""


def digest(value):
    return sha256(canonical_json(value).encode("utf-8")).hexdigest()


def require_request_key(key):
    if not isinstance(key, str) or not key.strip() or "\0" in key or len(key.encode("utf-8")) > 512:
        raise ExecutionError("真实模型调用需要稳定的请求键。", code="request_key_required")


def _unknown(call_id, reason=""):
    message = f"模型调用 {call_id} 的结果尚未确认，请先核对供应商记录。"
    return ExecutionError(message + (" " + reason if reason else ""), code="model_outcome_unknown")


def _dispatch_lock(call_id):
    return "orchpact.model-dispatch:" + call_id


@dataclass(frozen=True)
class ModelCommand:
    store: object
    workspace_id: str
    owner_id: str
    boundary: str
    command_fingerprint: str
    run_id: str | None = None
    max_credits: int | None = None
    trace_trial: bool = False
    action_key_fingerprint: str | None = None
    retry_of: str | None = None
    previous_attempts: tuple[str, ...] = ()

    def wait_action(self, conn, *, actor_id, request_key, retry_failed):
        key = digest([actor_id, request_key])
        command = replace(self, action_key_fingerprint=key)
        if retry_failed is not None:
            call_id = _call_uuid(retry_failed)
            lineage = conn.execute("""
                WITH RECURSIVE previous AS (
                    SELECT call_id, command_fingerprint, retry_of, failure_code, 0 AS depth
                    FROM orchpact_model_calls WHERE call_id=%s AND run_id=%s AND boundary=%s
                    UNION ALL
                    SELECT p.call_id, p.command_fingerprint, p.retry_of, p.failure_code, prior.depth + 1
                    FROM orchpact_model_calls p JOIN previous prior ON p.call_id=prior.retry_of
                    WHERE p.run_id=%s AND p.boundary=%s
                )
                SELECT command_fingerprint, failure_code FROM previous ORDER BY depth
            """, (call_id, self.run_id, self.boundary, self.run_id, self.boundary)).fetchall()
            if (not lineage or not lineage[0]["failure_code"]
                    or lineage[-1]["command_fingerprint"] != self.command_fingerprint):
                raise ExecutionError("只能重试当前等待点同一操作的已核实失败。",
                                     code="retry_not_available")
            command = replace(command, retry_of=call_id,
                              command_fingerprint=digest(["model-action-retry", self.command_fingerprint, call_id]),
                              previous_attempts=tuple(row["command_fingerprint"] for row in lineage))
        reused = conn.execute("""
            SELECT 1 FROM orchpact_model_calls
            WHERE run_id=%s AND action_key_fingerprint=%s AND (boundary, command_fingerprint)<>(%s,%s)
            LIMIT 1
        """, (self.run_id, key, self.boundary, command.command_fingerprint)).fetchone()
        if reused:
            raise ExecutionError("重试失败操作须使用新的请求键。", code="idempotency_conflict")
        command.check_wait(conn)
        return command

    def check_wait(self, conn):
        """A rolled-back revision with dispatched effects already owns this waiting transition."""
        different = conn.execute("""
            SELECT 1 FROM orchpact_model_calls c
            WHERE c.run_id=%s AND c.boundary=%s AND c.command_fingerprint<>%s
              AND (NOT c.completed OR NOT EXISTS (
                SELECT 1 FROM orchpact_model_calls f
                WHERE (f.run_id, f.boundary, f.command_fingerprint) = (c.run_id, c.boundary, c.command_fingerprint)
                  AND f.failure_code IS NOT NULL
              ))
            LIMIT 1
        """, (self.run_id, self.boundary, self.command_fingerprint)).fetchone()
        if different:
            failed = conn.execute("""
                SELECT call_id::text, result, failure_code FROM orchpact_model_calls
                WHERE run_id=%s AND boundary=%s AND command_fingerprint=%s AND failure_code IS NOT NULL
            """, (self.run_id, self.boundary, self.command_fingerprint)).fetchone()
            if failed:
                raise ExecutionError(failed["result"], code=failed["failure_code"], failed_call_id=failed["call_id"])
            raise ExecutionError("该等待点已有模型操作，请先恢复原请求。", code="idempotency_conflict")

    def invoke(self, model, location, fingerprint, dispatch, *, exchange=None, prior_locations=()):
        purpose = "runtime" if self.run_id else "author"
        key = (self.workspace_id, self.owner_id, purpose, self.boundary, location)
        with self.store.transaction() as conn:
            # Serialize first reservations, including concurrent author requests with no run row.
            conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (canonical_json(key),))
            previous = conn.execute("""
                SELECT call_id::text, command_fingerprint, input_fingerprint, completed, failure_code, result
                FROM orchpact_model_calls
                WHERE workspace_id=%s AND owner_id=%s AND purpose=%s AND boundary=%s AND location=%s
            """, key).fetchone()
            if previous:
                if (previous["input_fingerprint"], previous["command_fingerprint"]) != (fingerprint, self.command_fingerprint):
                    raise ExecutionError("同一模型调用位置已用于其他输入。", code="idempotency_conflict")
                if not previous["completed"]:
                    raise _unknown(previous["call_id"])
                if previous["failure_code"]:
                    raise ExecutionError(previous["result"], code=previous["failure_code"],
                                         failed_call_id=previous["call_id"])
                return previous["result"]
            if prior_locations:
                prior = conn.execute("""
                    SELECT input_fingerprint, result FROM orchpact_model_calls
                    WHERE workspace_id=%s AND owner_id=%s AND purpose=%s AND boundary=%s
                      AND location=ANY(%s) AND completed AND failure_code IS NULL
                    ORDER BY array_position(%s, location)
                    LIMIT 1
                """, (*key[:-1], list(prior_locations), list(prior_locations))).fetchone()
                if prior:
                    if prior["input_fingerprint"] != fingerprint:
                        raise ExecutionError("重试时，已保存的模型结果与当前输入不匹配。", code="idempotency_conflict")
                    return prior["result"]
            reserved = None
            if model.interface == "core.text" and (self.max_credits is not None or not self.run_id):
                from .legacy_metering import policy
                reserved = policy().reserve(conn, workspace=self.workspace_id, run_id=self.run_id,
                                            max_credits=self.max_credits, require_workspace_quota=self.store.require_model_quota)
            call_id = str(uuid4())
            conn.execute("""
                INSERT INTO orchpact_model_calls (workspace_id, owner_id, purpose, boundary, location, call_id,
                    run_id, command_fingerprint, input_fingerprint, implementation_id, reserved_credits,
                    action_key_fingerprint, retry_of)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            """, (*key, call_id, self.run_id, self.command_fingerprint, fingerprint, model.implementation_id,
                  reserved, self.action_key_fingerprint, self.retry_of))
            # Commit the reservation before sending. The connection's session lock also
            # prevents an operator from settling the call while this process can send it.
            conn.execute("SELECT pg_advisory_lock(hashtextextended(%s, 0))", (_dispatch_lock(call_id),))
            conn.commit()
            failure_code = None
            try:
                value = dispatch(call_id)
            except (ModelRequestRejected, ModelResponseInvalid) as error:
                value, failure_code = str(error), error.code
            except ModelError as error:
                raise _unknown(call_id, str(error)) from error
            except (OSError, ValueError) as error:
                raise _unknown(call_id) from error
            winner = conn.execute("""
                UPDATE orchpact_model_calls SET result=%s, failure_code=%s, completed=true
                WHERE call_id=%s AND NOT completed RETURNING call_id
            """, (Jsonb(value), failure_code, call_id)).fetchone()
            if not winner:
                stored = conn.execute("SELECT result, failure_code FROM orchpact_model_calls WHERE call_id=%s", (call_id,)).fetchone()
                if (stored["result"], stored["failure_code"]) != (value, failure_code):
                    raise ExecutionError("供应商响应与已核对的回执不符。", code="idempotency_conflict")
            if exchange is not None:
                exchange.save(conn, call_id, value, failure_code)
        if failure_code:
            raise ExecutionError(value, code=failure_code, failed_call_id=call_id)
        return value

    def record(self, model, location, prompt, args, output_type, types, *, workflow, node):
        exchange = RemoteExchange(self.run_id, workflow, node, args) if self.trace_trial else None
        if exchange is not None:
            model = replace(model, observe_reply=exchange.observe)
        fingerprint = digest([model.implementation_id, prompt, args, output_type])
        def generate(key):
            provider = self.dispatch_binding(model, key)
            result = provider.invoke_record(prompt=prompt, args=args, output_type=output_type, types=types, request_key=key)
            try:
                _check_value({"types": types}, result, output_type)
            except ExecutionError as error:
                raise ModelResponseInvalid(str(error)) from None
            return result

        prior_locations = tuple(canonical_json([attempt, location]) for attempt in self.previous_attempts)
        return self.invoke(model, canonical_json([self.command_fingerprint, location]), fingerprint, generate,
                           exchange=exchange, prior_locations=prior_locations)

    def dispatch_binding(self, model, call_id):
        if isinstance(model, ExternalTextBinding):
            return replace(model, effect_context=EffectContext(self.workspace_id, self.owner_id, self.run_id, call_id))
        return model


class _AuthoringBinding:
    interface = "core.text"

    def __init__(self, store, model, workspace_id, owner_id, key):
        self.store, self.model = store, model
        self.workspace_id, self.owner_id, self.key = workspace_id, owner_id, key

    def invoke(self, *, prompt, args):
        fingerprint = digest([prompt, args])
        command = ModelCommand(self.store, self.workspace_id, self.owner_id, self.key, fingerprint)
        return command.invoke(self.model, "parse", fingerprint, lambda key: command.dispatch_binding(self.model, key).invoke(
            prompt=prompt, args=args, request_key=key))


def authoring_binding(store, model, *, workspace_id, actor_id, request_key):
    require_request_key(request_key)
    return _AuthoringBinding(store, model, workspace_id, actor_id, request_key)


def _call_uuid(call_id):
    try:
        return str(UUID(str(call_id)))
    except ValueError as error:
        raise ExecutionError("请输入有效的模型调用编号。") from error


def pending_model_calls(store, *, workspace_id, call_id=None, limit=100):
    """List unresolved call identifiers for trusted workspace operators."""
    if type(limit) is not int or not 1 <= limit <= 500:
        raise ExecutionError("待核对调用列表的上限须在 1 到 500 之间。")
    call_id = _call_uuid(call_id) if call_id is not None else None
    with store.transaction() as conn:
        return conn.execute("""
            SELECT call_id::text, implementation_id, purpose, run_id::text
            FROM orchpact_model_calls
            WHERE workspace_id=%s AND NOT completed AND (%s::uuid IS NULL OR call_id=%s)
            ORDER BY call_id
            LIMIT %s
        """, (workspace_id, call_id, call_id, limit)).fetchall()


def _reconciled_result(row, result):
    if row["purpose"] == "author":
        _check_value({}, result, "Text")
        return
    # Even older calls already carry their exact instruction stack as part of the
    # durable location key. Its last PC identifies the model CALL in the frozen IR.
    program = row["program"]
    try:
        fingerprint, pcs = json.loads(row["location"])
        pc = pcs[-1]
        if fingerprint != row["command_fingerprint"] or type(pc) is not int or pc < 0:
            raise ValueError
        instruction = program["instructions"][pc]
        operand = instruction["operand"]
        if instruction["pc"] != pc or instruction["op"] != "CALL" or (
            not model_resource(program["resources"][operand["target"]])
        ):
            raise ValueError
        output = operand["result"]["type"]
    except (KeyError, TypeError, IndexError, ValueError) as error:
        raise ExecutionError("无法定位此模型调用的冻结输出契约。", code="invalid_checkpoint") from error
    _check_value(program, result, output)


_VERIFIED_FAILURES = {
    "not-executed": ("model_request_rejected", "供应商已核实，此次模型调用未执行且未计费。"),
    "rejected": ("model_request_rejected", "供应商已核实，此次模型调用被拒绝且未计费。"),
    "invalid-response": ("model_response_invalid", "供应商已核实，此次调用的原始结果无法按输出契约使用。"),
}


def _reconcile(store, *, workspace_id, call_id, implementation_id, provider_receipt,
               result, outcome=None):
    _check_value({}, provider_receipt, "NonemptyText")
    call_id = _call_uuid(call_id)
    failure_code, failure_receipt = None, None
    if outcome is not None:
        failure_code, result = _VERIFIED_FAILURES[outcome]
        failure_receipt = {"outcome": outcome, "receipt": provider_receipt}
        provider_receipt = None

    with store.transaction() as conn:
        row = conn.execute("""
            SELECT c.purpose, c.completed, c.result, c.failure_code, c.provider_receipt,
                   c.verified_failure, c.location, c.command_fingerprint, r.program
            FROM orchpact_model_calls c LEFT JOIN orchpact_runs r USING (run_id, workspace_id, owner_id)
            WHERE c.workspace_id=%s AND c.call_id=%s AND c.implementation_id=%s FOR UPDATE OF c
        """, (workspace_id, call_id, implementation_id)).fetchone()
        if not row:
            raise ExecutionError("未找到此工作空间与模型的调用。", code="not_found")
        if row["completed"]:
            if (row["failure_code"], row["result"], row["provider_receipt"], row["verified_failure"]) == (
                failure_code, result, provider_receipt, failure_receipt
            ):
                return
            raise ExecutionError("供应商调用已经有固定结果。", code="idempotency_conflict")
        idle = conn.execute("SELECT pg_try_advisory_xact_lock(hashtextextended(%s, 0)) AS idle",
                            (_dispatch_lock(call_id),)).fetchone()["idle"]
        if not idle:
            raise ExecutionError("模型调用仍在处理，待原请求结束后再核对供应商记录。", code="model_call_in_flight")
        if failure_code is None:
            _reconciled_result(row, result)
        conn.execute("""
            UPDATE orchpact_model_calls
            SET result=%s, failure_code=%s, provider_receipt=%s, verified_failure=%s, completed=true
            WHERE call_id=%s
        """, (Jsonb(result), failure_code, provider_receipt,
              Jsonb(failure_receipt) if failure_receipt else None, call_id))


def reconcile_model_result(store, *, workspace_id, call_id, implementation_id, provider_receipt, result):
    """Save the original verified response, validated against the call's frozen contract."""
    _reconcile(store, workspace_id=workspace_id, call_id=call_id, implementation_id=implementation_id,
               provider_receipt=provider_receipt, result=result)


def reconcile_model_failure(store, *, workspace_id, call_id, implementation_id, provider_receipt, outcome):
    """Close an unresolved call after a trusted operator has verified its failure."""
    if not isinstance(outcome, str) or outcome not in _VERIFIED_FAILURES:
        raise ExecutionError("请选择已核实的终态：未执行、已拒绝或原始响应无效。")
    _reconcile(store, workspace_id=workspace_id, call_id=call_id, implementation_id=implementation_id,
               provider_receipt=provider_receipt, result=None, outcome=outcome)
