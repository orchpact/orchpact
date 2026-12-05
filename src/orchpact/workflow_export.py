"""Extract a public entry and its dependencies from a validated, linked application."""

from copy import deepcopy
import re

from .schema import IDENT, require
from .workflow_libraries import verify_library


def export_workflow_plugin(source, *, workflow, package, entry):
    flows = source["workflows"]
    require(workflow in flows, "export.workflow", "unknown workflow")
    library = {"format": source["format"], "plugin": {"id": package, "exports": {entry: workflow}},
               "workflows": {}, "resources": {}, "types": {}, "prompts": {}}
    port_types = set()
    needs_review = False
    pending = [workflow]
    while pending:
        name = pending.pop()
        if name in library["workflows"]:
            continue
        flow = flows[name]
        library["workflows"][name] = deepcopy(flow)
        aliases = set()
        for kind in flow["inputs"].values():
            if isinstance(kind, str):
                port_types.add(kind)
            else:
                aliases.update(kind.get("requires", {}).values())
        output = flow["output"]
        port_types.update(output["cases"].values() if isinstance(output, dict) else [output])
        needs_review |= "requires_event" in flow
        for node in flow["nodes"].values():
            port_types.update(node.get("params", {}).values())
            if "CALL" in node:
                call = node["CALL"]
                target = call["target"]
                if target in flows:
                    pending.append(target)
                else:
                    aliases.add(target)
                if "prompt" in call:
                    prompt = call["prompt"]
                    library["prompts"][prompt] = source["prompts"][prompt]
                if "result" in call:
                    port_types.add(call["result"]["type"])
            if "AWAIT" in node:
                needs_review = True
                wait = node["AWAIT"]
                if "channel" in wait:
                    aliases.add(wait["channel"])
            if "ACCEPT" in node:
                needs_review = True
                policy = node["ACCEPT"]["policy"]
                library.setdefault("policies", {})[policy] = deepcopy(source["policies"][policy])
        for alias in aliases:
            resource = source["resources"][alias]
            library["resources"][alias] = deepcopy(resource)
            port_types.update(resource.get("inputs", {}).values())
            if "output" in resource:
                port_types.add(resource["output"])

    if needs_review or any("Event<" in kind for kind in port_types):
        library["review"] = deepcopy(source["review"])
        port_types.update(source["review"]["subjects"])
    # Preserve nominal types, including the contents of records, lists and revision handles.
    while port_types:
        kind = port_types.pop()
        for name in re.findall(IDENT, kind):
            if name in library["types"] or name not in source["types"]:
                continue
            descriptor = source["types"][name]
            library["types"][name] = deepcopy(descriptor)
            port_types.update(descriptor.get("record", {}).values())
            port_types.update(descriptor[k] for k in ("source", "payload", "list") if k in descriptor)
    verify_library(library, lambda _: None)
    return library
