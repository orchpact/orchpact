"""Local media capabilities for the picture-book workflow."""

from base64 import b64decode, b64encode
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from orchpact.machine import ExecutionError
from orchpact.plugins import Plugin


TYPES = {
    "BookSources": {"files_media": ["application/pdf", "image/png", "image/jpeg", "application/zip"]},
    "PageImages": {"files_media": ["image/jpeg"]},
    "Pages": {"record": {"images": "PageImages", "evidence": "NonemptyText", "count": "NonemptyText"}},
    "ScriptStatus": {"enum": ["ready", "invalid"]},
    "ScriptCheck": {"record": {"status": "ScriptStatus", "feedback": "NonemptyText"}},
    "Mp4": {"file_media": "video/mp4"},
    "StoryVideo": {"record": {"video": "Mp4", "narration": "NonemptyText"}},
}


def _file(path, media):
    return {"media_type": media, "data": b64encode(path.read_bytes()).decode("ascii")}


def read_pages(*, prompt, args):
    from .pages import extract_book

    with TemporaryDirectory(prefix="orchpact-pages-") as directory:
        try:
            pages = extract_book(args["book"], Path(directory))
        except ValueError as error:
            raise ExecutionError(str(error)) from error
        evidence = [f"第 {i} 页：{page.text or '请看本页图画'}" for i, page in enumerate(pages, 1)]
        return {"images": [_file(page.image, "image/jpeg") for page in pages],
                "evidence": "\n\n".join(evidence), "count": str(len(pages))}


def _shots(script, count):
    from .render import MAX_NARRATION_CHARS, MOTIONS, valid_motion

    lines = [line for line in script.splitlines() if line.strip()]
    if len(lines) != count:
        raise ValueError(f"绘本有 {count} 页，分镜稿有 {len(lines)} 行。请为每页写一行。")
    shots = []
    for page, line in enumerate(lines, 1):
        fields = [part.strip() for part in re.split(r"[|｜]", line, maxsplit=2)]
        if len(fields) != 3 or fields[0] != str(page):
            raise ValueError(f"第 {page} 行须按「{page} | 镜头 | 中文旁白」填写。")
        _, motion, narration = fields
        if not valid_motion(motion):
            raise ValueError(f"第 {page} 页的镜头可选 {'、'.join(MOTIONS)}，"
                             "或 sway@x,y,w,h、ripple@x,y,w,h（百分比整数，区域须在页内）。")
        if not 1 <= len(narration) <= MAX_NARRATION_CHARS:
            raise ValueError(f"第 {page} 页的旁白须为 1 至 {MAX_NARRATION_CHARS} 字。")
        shots.append((motion, narration))
    return shots


def check_script(*, prompt, args):
    script = args["script"]
    try:
        _shots(script, int(args["count"]))
    except ValueError as error:
        return {"status": "invalid", "feedback": f"{error}\n\n当前分镜稿\n{script}"}
    return {"status": "ready", "feedback": "每页已匹配旁白和镜头。"}


def make_movie(*, prompt, args):
    from PIL import Image
    from .pages import MAX_EDGE
    from .render import render_video

    with TemporaryDirectory(prefix="orchpact-movie-") as directory:
        root = Path(directory)
        images = []
        try:
            shots = _shots(args["script"], len(args["images"]))
            motions, narrations = zip(*shots)
            for i, file in enumerate(args["images"], 1):
                page = root / f"page-{i}.jpg"
                page.write_bytes(b64decode(file["data"], validate=True))
                # A different workflow can invoke this capability with its own image producer.
                with Image.open(page, formats=("JPEG",)) as image:
                    if max(image.size) > MAX_EDGE:
                        raise ValueError(f"第 {i} 页超过 {MAX_EDGE} 像素，请先解析绘本。")
                    image.load()
                images.append(page)
            output = root / "story.mp4"
            render_video(images, narrations, output, motions=motions)
        except (ValueError, OSError, Image.DecompressionBombError) as error:
            raise ExecutionError(f"合成绘本视频失败。{error}") from error
        script = "\n\n".join(f"第 {i} 页\n{text}" for i, text in enumerate(narrations, 1))
        return {"narration": script, "video": _file(output, "video/mp4")}


def page_plugin():
    return Plugin(name="绘本页面解析", interface="picturebook.pages.read@1", inputs={"book": "BookSources"},
                  output="Pages", types=TYPES, effects=("plugin.picturebook_pages", "artifact.create"),
                  usage="book", invoke=read_pages)


def script_plugin():
    return Plugin(name="逐页分镜核对", interface="picturebook.script.check@1",
                  inputs={"script": "NonemptyText", "count": "NonemptyText"}, output="ScriptCheck",
                  types=TYPES, effects=("plugin.picturebook_script",), usage="book", invoke=check_script)


def movie_plugin():
    return Plugin(name="绘本动画与配音", interface="picturebook.movie.render@1",
                  inputs={"images": "PageImages", "script": "NonemptyText"}, output="StoryVideo",
                  types=TYPES, effects=("plugin.picturebook_movie", "artifact.create"), usage="book", invoke=make_movie)
