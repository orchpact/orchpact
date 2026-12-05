"""Standalone deterministic Word renderer for the Orchpact offline plugin SDK."""

from base64 import b64decode, b64encode
from io import BytesIO
from xml.etree import ElementTree as ET
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile, ZipInfo

from orchpact.plugins import Plugin


MEDIA = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
WORD = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
CONTENT = "http://schemas.openxmlformats.org/package/2006/content-types"
RELS = "http://schemas.openxmlformats.org/package/2006/relationships"
DOC_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument"


def render_word(*, prompt, args):
    document = ET.Element(f"{{{WORD}}}document")
    body = ET.SubElement(document, f"{{{WORD}}}body")
    for line in [args["title"], *args["body"].splitlines()]:
        paragraph = ET.SubElement(body, f"{{{WORD}}}p")
        run = ET.SubElement(paragraph, f"{{{WORD}}}r")
        text = ET.SubElement(run, f"{{{WORD}}}t", {"{http://www.w3.org/XML/1998/namespace}space": "preserve"})
        text.text = line

    manifest = ET.Element("Types", xmlns=CONTENT)
    ET.SubElement(manifest, "Default", Extension="rels", ContentType="application/vnd.openxmlformats-package.relationships+xml")
    ET.SubElement(manifest, "Default", Extension="xml", ContentType="application/xml")
    ET.SubElement(manifest, "Override", PartName="/word/document.xml",
                  ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml")
    relationships = ET.Element("Relationships", xmlns=RELS)
    ET.SubElement(relationships, "Relationship", Id="doc", Type=DOC_REL, Target="word/document.xml")

    output = BytesIO()
    with ZipFile(output, "w") as docx:
        for path, element in (("[Content_Types].xml", manifest), ("_rels/.rels", relationships),
                              ("word/document.xml", document)):
            # Fixed ZIP timestamps keep identical inputs byte-for-byte reproducible.
            docx.writestr(ZipInfo(path), ET.tostring(element, encoding="utf-8", xml_declaration=True),
                          compress_type=ZIP_DEFLATED)
    return {"media_type": MEDIA, "data": b64encode(output.getvalue()).decode("ascii")}


def present_candidate(candidate):
    """Read the actual preview file produced by the report plugin, including edited bindings."""
    payload = candidate["payload"]
    if not isinstance(payload, dict) or payload.get("media_type") != MEDIA:
        return {}
    try:
        with ZipFile(BytesIO(b64decode(payload["data"], validate=True))) as docx:
            part = docx.getinfo("word/document.xml")
            if part.file_size > 8 * 1024 * 1024:
                return {}
            document = ET.fromstring(docx.read(part))
    except (BadZipFile, ET.ParseError, ValueError, KeyError):
        return {}
    paragraphs = ["".join("\n" if element.tag == f"{{{WORD}}}br" else element.text or ""
                          for element in paragraph.iter() if element.tag in {f"{{{WORD}}}t", f"{{{WORD}}}br"})
                  for paragraph in document.iter(f"{{{WORD}}}p")]
    return {"preview_paragraphs": paragraphs}


def provide():
    """Declare the versioned workflow interface supplied by this installed distribution."""
    return Plugin(
        name="Word 导出",
        interface="document.word.render@1",
        inputs={"title": "NonemptyText", "body": "NonemptyText"},
        output="Docx",
        types={"Docx": {"file_media": MEDIA}},
        effects=("plugin.word", "artifact.create"),
        usage="request",
        recovery="replay_safe",
        invoke=render_word,
        present=present_candidate,
    )


def template_provider():
    from .template import provide as template

    return template()
