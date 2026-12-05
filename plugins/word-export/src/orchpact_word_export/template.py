"""Fill named slots in a DOCX while retaining the template's Office XML and styles."""

from base64 import b64decode, b64encode
from bisect import bisect_right
from copy import copy
from functools import partial
from io import BytesIO
import re
from xml.dom import Node, minidom
from xml.parsers.expat import ExpatError
from zipfile import BadZipFile, ZipFile

from orchpact.plugins import Plugin, PluginError

from . import CONTENT, MEDIA, WORD, present_candidate


MAX_BYTES = 8 * 1024 * 1024
SLOT = re.compile(r"\{\{([^{}\r\n]+)\}\}")
FIELDS = {"title", "body"}


def _word_text(paragraph):
    """Text boxes can contain nested paragraphs; only return this paragraph's runs."""
    result = []
    for node in paragraph.getElementsByTagNameNS(WORD, "t"):
        parent = node.parentNode
        while parent is not None and not (parent.namespaceURI == WORD and parent.localName == "p"):
            parent = parent.parentNode
        if parent is paragraph:
            result.append(node)
    return result


def _replace_text(node, value):
    # Word represents a line break as a sibling of w:t inside the same run.
    doc, run = node.ownerDocument, node.parentNode
    prefix = node.prefix + ":" if node.prefix else ""
    for index, line in enumerate(value.split("\n")):
        if index:
            run.insertBefore(doc.createElementNS(WORD, prefix + "br"), node)
        text = node.cloneNode(False)
        text.setAttributeNS("http://www.w3.org/XML/1998/namespace", "xml:space", "preserve")
        text.appendChild(doc.createTextNode(line))
        run.insertBefore(text, node)
    run.removeChild(node)


def _transform(xml, fields=None):
    if b"<!DOCTYPE" in xml.upper():
        raise PluginError("模板 XML 不支持文档类型声明。")
    found = set()
    expanded = len(xml)
    doc = minidom.parseString(xml)
    with doc:
        root = doc.documentElement
        if root.namespaceURI != WORD or root.localName != "document":
            raise PluginError("模板缺少有效的 Word 正文。")
        for paragraph in doc.getElementsByTagNameNS(WORD, "p"):
            nodes = _word_text(paragraph)
            texts = ["".join(child.data for child in node.childNodes
                             if child.nodeType in (Node.TEXT_NODE, Node.CDATA_SECTION_NODE)) for node in nodes]
            joined = "".join(texts)
            matches = list(SLOT.finditer(joined))
            if not matches:
                continue
            ends = []
            offset = 0
            for text in texts:
                offset += len(text)
                ends.append(offset)
            # Edit each affected text node once, retaining the runs on either side.
            edits = {}
            for match in matches:
                field = match.group(1)
                if field not in FIELDS:
                    raise PluginError(f"模板含未声明槽位：{field[:80]}。")
                found.add(field)
                if fields is None:
                    continue
                value = fields[field]
                expanded += len(value.encode("utf-8")) - len(match.group())
                if expanded > MAX_BYTES:
                    raise PluginError("填充后的 Word 正文超过大小限制。")
                first = bisect_right(ends, match.start())
                last = bisect_right(ends, match.end() - 1)
                for index in range(first, last + 1):
                    start = ends[index - 1] if index else 0
                    edits.setdefault(index, []).append((max(0, match.start() - start),
                                                        min(len(texts[index]), match.end() - start),
                                                        value if index == first else ""))
            for index, changes in edits.items():
                original = texts[index]
                offset = 0
                pieces = []
                for start, end, replacement in changes:
                    pieces.extend((original[offset:start], replacement))
                    offset = end
                pieces.append(original[offset:])
                _replace_text(nodes[index], "".join(pieces))
        missing = sorted(FIELDS - found)
        if missing:
            raise PluginError("模板缺少槽位：" + "、".join(missing))
        if fields is not None:
            output = doc.toxml(encoding="utf-8")
            if len(output) > MAX_BYTES:
                raise PluginError("填充后的 Word 正文超过大小限制。")
            return output


def _render(parts, *, prompt, args):
    output = BytesIO()
    with ZipFile(output, "w") as package:
        for info, data in parts:
            if info.filename == "word/document.xml":
                data = _transform(data, args)
            package.writestr(copy(info), data)
    if output.tell() > MAX_BYTES:
        raise PluginError("Word 文件超过大小限制。")
    return {"media_type": MEDIA, "data": b64encode(output.getvalue()).decode("ascii")}


def configure(values):
    try:
        with ZipFile(BytesIO(b64decode(values["template"]["data"], validate=True))) as package:
            table = package.infolist()
            if (sum(info.file_size for info in table) > MAX_BYTES
                    or len({info.filename for info in table}) != len(table)):
                raise PluginError("模板包内容超限或包含重复条目。")
            # Validate both package structure and the slots before any model call.
            types = package.read("[Content_Types].xml")
            if b"<!DOCTYPE" in types.upper():
                raise PluginError("模板清单不支持文档类型声明。")
            with minidom.parseString(types) as doc:
                overrides = doc.getElementsByTagNameNS(CONTENT, "Override")
                if not any(o.getAttribute("PartName") == "/word/document.xml"
                           and o.getAttribute("ContentType") ==
                           "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"
                           for o in overrides):
                    raise PluginError("模板包缺少 DOCX 正文类型。")
            _transform(package.read("word/document.xml"))
            parts = [(info, package.read(info)) for info in table]
    except (BadZipFile, ExpatError, KeyError, RuntimeError, NotImplementedError) as error:
        raise PluginError("template 必须是有效且可读取的 DOCX 模板。") from error
    return partial(_render, parts)


def _unbound(*, prompt, args):
    raise PluginError("请绑定 template 配置后再渲染。")


def provide():
    return Plugin(name="Word 模板渲染", interface="document.word.template@1",
                  inputs={"title": "NonemptyText", "body": "NonemptyText"},
                  output="Docx", types={"Docx": {"file_media": MEDIA}},
                  effects=("plugin.word", "artifact.create"), usage="request", recovery="replay_safe",
                  invoke=_unbound, present=present_candidate, configure=configure,
                  install_inputs={"template": {"type": "file", "media_type": MEDIA,
                                               "required": True, "label": "固定 Word 模板"}})
