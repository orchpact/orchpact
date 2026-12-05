"""Presentation adapter for the local report regression fixture."""


def supports_report_form(program):
    entry = program["workflows"][program["application"]["entry"]]
    inputs = entry["inputs"]
    if set(inputs) != {"topic", "material", "format"}:
        return False
    if not all(inputs[name] in ("Text", "NonemptyText") for name in ("topic", "material")):
        return False
    formats = inputs["format"]
    output = entry["output"]
    if not (isinstance(formats, dict) and set(formats["enum"]) <= {"text", "docx"}
            and isinstance(output, dict) and output["by_input"] == "format"):
        return False
    for value, kind in output["cases"].items():
        if not kind.startswith("Accepted<") or not kind.endswith(">"):
            return False
        candidate = program["types"].get(kind[len("Accepted<"):-1], {})
        if candidate.get("tag") != value:
            return False
        payload = candidate["payload"]
        if value == "text" and payload not in ("Text", "NonemptyText"):
            return False
        if value == "docx" and program["types"].get(payload, {}).get("file_media") != (
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document"):
            return False
    actions = program.get("review", {}).get("actions", {})
    revise, confirm = actions.get("revise", {}), actions.get("confirm", {})
    return (set(actions) == {"revise", "confirm"}
            and revise.get("fields") in ({"note": "Text"}, {"note": "NonemptyText"})
            and "form" in revise.get("via", ())
            and confirm.get("fields") == {}
            and "explicit_confirmation" in confirm.get("via", ()))


def report_form(program, available):
    entry = program["application"]["entry"]
    spec = program["workflows"][entry]["inputs"]["format"]
    formats = []
    for fmt in spec["enum"]:
        required = {name for partition in program["partitions"][entry] if partition["inputs"]["format"] == fmt
                    for name in partition["required_resources"]}
        missing = sorted(required - available)
        formats.append({"value": fmt, "available": not missing, "missing": missing})
    return {"formats": formats, "default_format": spec.get("default", spec["enum"][0])}
