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

    def invoke(self, *, prompt, args, output_fields=None):
        if self.accepts_output_fields and output_fields is not None:
            return self.handler(prompt=prompt, args=args, output_fields=output_fields)
        return self.handler(prompt=prompt, args=args)
