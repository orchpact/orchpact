"""Check an incoming action against the registered AWAIT before consuming it."""

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType


BIND_FIELDS = ("instance_id", "wait_id", "candidate_id", "source_revision", "payload_sha256")


class ReviewError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class ValidatedAction:
    kind: str
    binding: Mapping[str, str | int]
    fields: Mapping[str, str]
    actor_id: str
    channel: str


def validate_action(form: Mapping, wait: Mapping, action: object, *, actor_id: str,
                    channel: str, granted_role: str | None = None) -> ValidatedAction:
    """Validate against a trusted compiled form and the current stored wait.

    actor_id comes from authentication. channel comes from the server interaction
    that produced the event. The caller owns the transaction that consumes the wait.
    """
    bound = form.get("bind", ())
    if (form.get("actor") != "instance.owner" or len(bound) != len(BIND_FIELDS)
            or set(bound) != set(BIND_FIELDS)):
        raise ReviewError("invalid_form", "The form must bind the instance owner and all candidate fields.")
    interaction = wait.get("interaction") or {}
    owner = wait.get("owner_id")
    if interaction.get("actor", "owner") == "owner":
        authorized = actor_id == owner
    else:
        authorized = (interaction.get("actor") == "reviewer" and actor_id != owner
                      and granted_role is not None and granted_role == interaction.get("role"))
    if not isinstance(actor_id, str) or not actor_id or not authorized:
        raise ReviewError("wrong_actor", "当前身份不能处理这个待办。")
    if wait.get("status") != "open":
        raise ReviewError("wait_closed", "The candidate wait is closed.")
    if not isinstance(action, dict) or action.keys() != {"kind", "binding", "fields"}:
        raise ReviewError("invalid_action", "An action must contain exactly kind, binding and fields.")

    kind = action["kind"]
    actions = form["actions"]
    if not isinstance(kind, str) or kind not in actions or (interaction and kind not in interaction["actions"]):
        raise ReviewError("unknown_action", "The form does not offer this action.")
    rule = actions[kind]
    if channel not in rule["via"]:
        raise ReviewError("wrong_channel", "The interaction did not authorize this action.")

    binding = action["binding"]
    if not isinstance(binding, dict) or binding.keys() != set(BIND_FIELDS):
        raise ReviewError("invalid_binding", "The action must identify the complete candidate binding.")
    for key in BIND_FIELDS:
        actual = binding[key]
        expected = wait[key]
        if type(actual) is not type(expected) or actual != expected:
            raise ReviewError("stale_binding", f"{key} differs from the registered candidate wait.")

    fields = action["fields"]
    declared = rule["fields"]
    if not isinstance(fields, dict) or fields.keys() != declared.keys():
        raise ReviewError("invalid_fields", "The submitted fields must match the action declaration.")
    for name, dtype in declared.items():
        if dtype not in ("NonemptyText", "Text"):
            raise ReviewError("invalid_form", f"Unsupported form field type {dtype!r}.")
        value = fields[name]
        if not isinstance(value, str) or (dtype == "NonemptyText" and not value.strip()):
            raise ReviewError("invalid_fields", f"{name} must be {dtype}.")

    return ValidatedAction(kind, MappingProxyType(dict(binding)), MappingProxyType(dict(fields)),
                           actor_id, channel)
