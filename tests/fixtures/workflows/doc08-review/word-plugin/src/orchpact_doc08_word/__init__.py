"""Offline Word renderer for the enterprise delivery application's own DOC-08 template."""

from base64 import b64encode
from importlib.resources import files
from io import BytesIO
import json
import re
from xml.sax.saxutils import escape
from zipfile import ZipFile

from orchpact.plugins import Plugin

MEDIA = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
SLOT = re.compile(rb"{{([a-z_]+)}}")


def word_text(text):
    if re.search(r"[^\x09\x0a\x0d\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]", text):
        raise ValueError("材料包含 Word 无法存储的控制字符。")
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    return '</w:t><w:br/><w:t xml:space="preserve">'.join(map(escape, lines)).encode("utf-8")


def render(*, prompt, args):
    package = files(__package__)
    fields = json.loads(package.joinpath("baseline.json").read_bytes())
    fields["restore_check"] += f'\n项目名称　{args["project"]}\n经审核的恢复演练材料\n{args["material"]}'
    output = BytesIO()
    with package.joinpath("DOC-08.docx").open("rb") as source, ZipFile(source) as template, ZipFile(output, "w") as doc:
        for part in template.infolist():
            data = template.read(part)
            if part.filename == "word/document.xml":
                if sorted(name.decode() for name in SLOT.findall(data)) != sorted(fields):
                    raise ValueError("DOC-08 模板字段与当前发行版本不匹配。")
                data = SLOT.sub(lambda m: word_text(fields[m[1].decode()]), data)
            doc.writestr(part, data)
    return {"media_type": MEDIA, "data": b64encode(output.getvalue()).decode("ascii")}


def provide():
    return Plugin(name="DOC-08 恢复演练 Word 模板", interface="document.recovery.word@1",
                  inputs={"project": "NonemptyText", "material": "NonemptyText"}, output="Docx",
                  types={"Docx": {"file_media": MEDIA}}, effects=("plugin.word", "artifact.create"),
                  usage="request", invoke=render)
