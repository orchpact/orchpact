"""Publish compiler-verified application versions and run their immutable instructions."""

from .compiler import compile_workflow
from .executor import _identifier, _run_id, _trial_row, _trial_scope
from .machine import ExecutionError


def _version(app_id, version):
    if not isinstance(app_id, str) or type(version) is not int or not 1 <= version <= 2147483647:
        raise ExecutionError("未找到该应用版本。", code="not_found")
    return app_id, version


class Releases:
    def __init__(self, executor):
        self.executor = executor
        self.store = executor.store

    def publish(self, definition, program_sha256, *, workspace_id):
        """Publish exactly the program whose successful compilation the author reviewed."""
        _identifier(workspace_id, "workspace")
        program = compile_workflow(definition)
        self.executor.validate_new_definition(program)
        if program["program_sha256"] != program_sha256:
            raise ExecutionError("当前定义已变更，请重新编译后发布。", code="stale_compilation")
        with self.store.transaction() as conn:
            pins = self.executor.publication_bindings(conn, workspace_id, program)
            return self.store.publish(conn, workspace_id, program, bindings=pins,
                                      presentation=definition.get("presentation"))

    def publish_trial(self, run_id, program_sha256, *, workspace_id, actor_id, app_id):
        """Publish the immutable program of the selected author's trial at its stored checkpoint."""
        scope = _trial_scope(workspace_id, actor_id, app_id)
        with self.store.transaction() as conn:
            trial = _trial_row(conn, scope, _run_id(run_id), "program, bindings, trial_source->'presentation' AS presentation, state->>'status' AS status")
            program = trial["program"]
            self.executor.validate_new_definition(program)
            if program["program_sha256"] != program_sha256:
                raise ExecutionError("选中的试运行与确认的快照摘要不符。", code="stale_compilation")
            if trial["status"] not in ("waiting", "completed"):
                raise ExecutionError("请选用已产生预览或已完成的试运行。", code="trial_not_ready")
            return self.store.publish(conn, workspace_id, program, bindings=trial["bindings"],
                                      presentation=trial["presentation"])

    def list(self, app_id, *, workspace_id):
        with self.store.transaction() as conn:
            return self.store.releases(conn, _identifier(workspace_id, "workspace"), app_id)

    def get(self, app_id, version, *, workspace_id):
        """Return the released program for the trusted host to describe the application."""
        with self.store.transaction() as conn:
            result = self.store.get_release(conn, _identifier(workspace_id, "workspace"), *_version(app_id, version))
        if result is None:
            raise ExecutionError("未找到该应用版本。", code="not_found")
        public = {key: result[key] for key in ("app_id", "version", "program_sha256", "program")}
        if result["presentation"] is not None:
            public["presentation"] = result["presentation"]
        return public

    def start(self, app_id, version, inputs, *, workspace_id, actor_id, request_key=None):
        return self.executor.start_published(*_version(app_id, version), inputs,
                                             workspace_id=workspace_id, actor_id=actor_id, request_key=request_key)

    def get_run(self, app_id, version, run_id, *, workspace_id, actor_id):
        return self.executor.get(run_id, workspace_id=workspace_id, actor_id=actor_id,
                                 release=_version(app_id, version))

    def submit(self, app_id, version, run_id, action, *, workspace_id, actor_id, channel, request_key, retry_failed=None):
        return self.executor.submit(run_id, action, workspace_id=workspace_id, actor_id=actor_id,
                                    channel=channel, request_key=request_key, release=_version(app_id, version),
                                    retry_failed=retry_failed)
