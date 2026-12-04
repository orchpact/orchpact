"""Editable source of a single frozen trial, including verified reconstruction of V1 IR."""

from .compiler import canonical_json, compile_workflow
from .machine import ExecutionError


def _reconstruct(program):
    """Undo V1's address lowering. No draft, runtime state or binding is an input."""
    if program["format"] != "orchpact.ir.v1":
        raise ValueError("unsupported instruction format")
    source = {key: program[key] for key in
              ("application", "budget", "resources", "types", "prompts", "review", "policies") if key in program}
    source.update(format="orchpact.v1", workflows={})
    rows = {row["pc"]: row for row in program["instructions"]}

    def destination(edge):
        return {"to": rows[edge["pc"]]["node"], "args": edge["args"]}

    for name, contract in program["workflows"].items():
        flow = {key: value for key, value in contract.items() if key != "entry_pc"}
        flow.update(entry=rows[contract["entry_pc"]]["node"], nodes={})
        source["workflows"][name] = flow
    for row in rows.values():
        node = {row["op"]: row["operand"]}
        # The compiler lowered both absent and explicitly empty ports to {}.
        if row["params"]:
            node["params"] = row["params"]
        if "next" in row:
            node["next"] = destination(row["next"])
        if "cases" in row:
            node["cases"] = {case: destination(edge) for case, edge in row["cases"].items()}
        source["workflows"][row["workflow"]]["nodes"][row["node"]] = node
    return source


def trial_document(source, program):
    kind = "reconstructed" if source is None else "frozen"
    try:
        if source is None:
            source = _reconstruct(program)
        # Compare both the actual instructions and their digest. JSON comparison
        # also distinguishes booleans from numbers despite Python's equality rules.
        if canonical_json(compile_workflow(source)) != canonical_json(program):
            raise ValueError("Source and stored IR differ")
    except (KeyError, TypeError, ValueError, AttributeError, RecursionError) as error:
        raise ExecutionError("无法校验这次试运行的工作流源码。", code="source_unavailable") from error
    return {"definition": source, "program_sha256": program["program_sha256"], "source_kind": kind}
