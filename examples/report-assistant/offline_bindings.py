"""The report assistant's offline text-model fixture."""

from orchpact.bindings import OfflineBinding


def write_report(*, prompt, args, output_fields=None):
    # Direct fixture callers can omit the contract. Compiled calls always have one.
    if output_fields is None:
        outline = prompt and prompt.startswith("列出报告提纲")
    else:
        outline = output_fields.keys() == {"points"}
    if outline:
        return {"points": f"一、{args['topic']}的进展\n二、材料中的证据\n三、待核实事项"}
    if "outline" in args:
        return {"title": f"{args['topic']}（初稿）", "body": f"{args['outline']}\n{args['material']}"}
    if "topic" in args:
        return {"title": f"{args['topic']}（初稿）", "body": f"{args['topic']}\n{args['material']}"}
    return {"title": f"{args['title']}（修订）", "body": f"{args['body']}\n修订意见：{args['note']}"}


def offline_bindings():
    return {"writer": OfflineBinding("core.text", "report.offline-writer@1", write_report, accepts_output_fields=True)}
