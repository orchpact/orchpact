"""Versioned, deterministic local handlers for the offline executor."""

from collections.abc import Callable
from dataclasses import dataclass


@dataclass(frozen=True)
class OfflineBinding:
    """A trusted, side-effect-free handler. A transaction may call it again after rollback."""

    interface: str
    implementation_id: str
    handler: Callable
    accepts_output_fields: bool = False
    receive_task: Callable | None = None

    def invoke(self, *, prompt, args, output_fields=None):
        if self.accepts_output_fields and output_fields is not None:
            return self.handler(prompt=prompt, args=args, output_fields=output_fields)
        return self.handler(prompt=prompt, args=args)


@dataclass(frozen=True)
class EffectContext:
    """Identity from the committed dispatch receipt, independent of workflow inputs."""

    workspace_id: str
    original_payer: str
    run_id: str | None
    call_id: str


@dataclass(frozen=True)
class ExternalTextBinding:
    """A workspace-authorized adapter; only the durable receipt boundary may dispatch."""
    interface: str
    implementation_id: str
    connection: object
    handler: Callable
    observe_reply: Callable | None = None
    effect_context: EffectContext | None = None

    def _dispatch(self, request_key, **kwargs):
        if self.effect_context is None or self.effect_context.call_id != request_key:
            raise ValueError("模型插件需要已登记的执行上下文。")
        return self.handler(connection=self.connection, request_key=request_key, observe_reply=self.observe_reply,
                            context=self.effect_context, **kwargs)

    def invoke(self, *, prompt, args, request_key):
        return self._dispatch(request_key, prompt=prompt, args=args, output_type=None, types={})

    def invoke_record(self, *, prompt, args, output_type, types, request_key):
        return self._dispatch(request_key, prompt=prompt, args=args, output_type=output_type, types=types)
