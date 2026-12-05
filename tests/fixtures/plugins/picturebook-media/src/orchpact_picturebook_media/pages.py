"""Bounded, local intake for picture-book pages. Paths and filenames stay host-owned."""

from base64 import b64decode
from binascii import Error as Base64Error
from dataclasses import dataclass
from io import BytesIO
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys
from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile

from PIL import Image, ImageOps, UnidentifiedImageError


MAX_PAGES = 32
MAX_FILE_BYTES = 8 * 1024 * 1024
MAX_INPUT_BYTES = 20 * 1024 * 1024
MAX_EXPANDED_BYTES = 32 * 1024 * 1024
MAX_IMAGE_BYTES = 20 * 1024 * 1024
MAX_PIXELS = 24_000_000
MAX_EDGE = 1280
TEXT_LIMIT = 4000
IMAGE_TYPES = {"image/jpeg": "JPEG", "image/png": "PNG"}
ZIP_TYPES = {"application/zip", "application/vnd.comicbook+zip", "application/x-cbz"}


@dataclass(frozen=True)
class Page:
    image: Path
    text: str


def _normalize(stream, expected, directory, index):
    path = directory / f"page-{index:03}.jpg"
    try:
        with Image.open(stream, formats=("JPEG", "PNG")) as source:
            if source.format != expected:
                raise ValueError("图片实际格式与声明不一致。")
            if source.width * source.height > MAX_PIXELS:
                raise ValueError("单张图片不能超过 2400 万像素。")
            if getattr(source, "n_frames", 1) != 1:
                raise ValueError("请用单帧截图作为绘本页面。")
            # Downsample before copying pixels for EXIF rotation or alpha compositing.
            source.thumbnail((MAX_EDGE, MAX_EDGE), Image.Resampling.LANCZOS)
            oriented = ImageOps.exif_transpose(source)
            if "A" in oriented.getbands() or "transparency" in oriented.info:
                rgba = oriented.convert("RGBA")
                rgb = Image.new("RGB", rgba.size, "white")
                rgb.paste(rgba, mask=rgba.getchannel("A"))
            else:
                rgb = oriented.convert("RGB")
            # Re-encode pixels only; do not carry source EXIF, location or comments.
            rgb.save(path, "JPEG", quality=88, optimize=True, exif=b"", icc_profile=None, comment=b"")
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, SyntaxError) as error:
        raise ValueError("无法读取 JPEG/PNG 页面，图片可能已损坏或过大。") from error
    return path


def _natural_order(info):
    # Zero-padded and very long numeric names can be compared without parsing integers.
    parts = []
    for part in re.split(r"([0-9]+)", info.filename):
        if part.isascii() and part.isdigit():
            digits = part.lstrip("0") or "0"
            parts.append((0, len(digits), digits))
        else:
            parts.append((1, part.casefold()))
    return parts, info.filename


def _archive(raw, directory):
    try:
        with ZipFile(BytesIO(raw)) as archive:
            members = archive.infolist()
            if len(members) > MAX_PAGES * 4:
                raise ValueError("压缩包内的文件项目过多。")
            entries = []
            for member in members:
                name = PurePosixPath(member.filename)
                if member.is_dir() or "__MACOSX" in name.parts or name.name in {".DS_Store", "Thumbs.db"}:
                    continue
                if member.flag_bits & 1 or member.compress_type not in (ZIP_STORED, ZIP_DEFLATED):
                    raise ValueError("请使用未加密的普通 ZIP/CBZ 压缩包。")
                if name.suffix.lower() not in {".jpg", ".jpeg", ".png"}:
                    raise ValueError("绘本 ZIP/CBZ 只支持 JPEG 和 PNG 页面。")
                entries.append(member)
            if not 1 <= len(entries) <= MAX_PAGES:
                raise ValueError(f"压缩包需包含 1 到 {MAX_PAGES} 页图片。")
            if (any(entry.file_size > MAX_FILE_BYTES for entry in entries)
                    or sum(entry.file_size for entry in entries) > MAX_EXPANDED_BYTES):
                raise ValueError("压缩包展开后的图片过大。")
            if len({entry.filename for entry in entries}) != len(entries):
                raise ValueError("压缩包内有重名页面。")
            pages = []
            for index, entry in enumerate(sorted(entries, key=_natural_order), 1):
                expected = "PNG" if entry.filename.lower().endswith(".png") else "JPEG"
                with archive.open(entry) as stream:
                    image = _normalize(BytesIO(stream.read()), expected, directory, index)
                pages.append(Page(image, ""))
            return pages
    except (BadZipFile, EOFError, OSError) as error:
        raise ValueError("无法读取绘本 ZIP/CBZ 文件。") from error


def _poppler(tool, args):
    try:
        result = subprocess.run([tool, *args], check=True, capture_output=True,
                                timeout=30, env={**os.environ, "LC_ALL": "C"})
    except FileNotFoundError as error:
        raise ValueError(f"解析 PDF 需要安装 Poppler 工具 {tool}。") from error
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
        raise ValueError("PDF 解析失败，请检查文件是否损坏或受密码保护。") from error
    return result.stdout


def _clean(text):
    return "\n".join(line.strip() for line in text.replace("\x00", "").splitlines()
                     if line.strip())[:TEXT_LIMIT]


def _pdf(raw, directory, read_text):
    if not raw.startswith(b"%PDF-"):
        raise ValueError("文件实际格式与 PDF 声明不一致。")
    source = directory / "book.pdf"
    source.write_bytes(raw)
    info = _poppler("pdfinfo", [source])
    match = re.search(rb"^Pages:\s+(\d+)\s*$", info, re.MULTILINE)
    if not match or not 1 <= int(match[1]) <= MAX_PAGES:
        raise ValueError(f"绘本 PDF 需包含 1 到 {MAX_PAGES} 页。")
    pages = []
    for index in range(1, int(match[1]) + 1):
        select = ["-f", str(index), "-l", str(index)]
        prefix = directory / "raster"
        _poppler("pdftoppm", [*select, "-scale-to", str(MAX_EDGE), "-singlefile", "-jpeg", source, prefix])
        with prefix.with_suffix(".jpg").open("rb") as stream:
            image = _normalize(stream, "JPEG", directory, index)
        text = ""
        if read_text:
            text_file = directory / "text.txt"
            _poppler("pdftotext", [*select, "-enc", "UTF-8", "-nopgbrk", source, text_file])
            with text_file.open("r", encoding="utf-8", errors="replace") as stream:
                text = _clean(stream.read(TEXT_LIMIT * 2))
        pages.append(Page(image, text))
    return pages


def _ocr(images):
    # The workflow also passes the page pixels to its vision model. A missing OCR
    # backend or a wordless page therefore remains a valid picture-book input.
    if sys.platform == "darwin" and shutil.which("osascript"):
        helper = Path(__file__).with_name("recognize.js")
        try:
            result = subprocess.run(["osascript", "-l", "JavaScript", helper, *images],
                                    capture_output=True, check=True, timeout=120)
            texts = json.loads(result.stdout)
            if isinstance(texts, list) and len(texts) == len(images) and all(isinstance(t, str) for t in texts):
                return [_clean(text) for text in texts]
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
    if shutil.which("tesseract"):
        try:
            result = subprocess.run(["tesseract", "--list-langs"], capture_output=True, check=True, timeout=10)
            langs = set(result.stdout.decode("ascii", "ignore").splitlines())
            use = "+".join(lang for lang in ("chi_sim", "chi_tra", "eng") if lang in langs)
            if use:
                texts = []
                for image in images:
                    result = subprocess.run(["tesseract", image, "stdout", "-l", use], capture_output=True, timeout=20)
                    text = result.stdout.decode("utf-8", "replace") if result.returncode == 0 else ""
                    texts.append(_clean(text))
                return texts
        except (OSError, subprocess.SubprocessError):
            pass
    return [""] * len(images)


def extract_book(files, directory, *, read_text=True):
    """Read one PDF/ZIP/CBZ or an ordered list of screenshot file payloads.

    The caller supplies a private temporary directory and owns its lifetime.
    Only normalized JPEGs and optional text are returned to the workflow.
    """
    if not isinstance(files, list) or not 1 <= len(files) <= MAX_PAGES:
        raise ValueError(f"请上传一本绘本，或按顺序上传 1 到 {MAX_PAGES} 张截图。")
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    pages = []
    total = 0
    for index, item in enumerate(files, 1):
        if not isinstance(item, dict) or not isinstance(item.get("media_type"), str):
            raise ValueError("绘本文件格式错误。")
        media = item["media_type"]
        data = item.get("data")
        if not isinstance(data, str) or not 0 < len(data) <= 4 * ((MAX_FILE_BYTES + 2) // 3):
            raise ValueError("单个上传文件不能超过 8 MiB。")
        if media not in IMAGE_TYPES and len(files) != 1:
            raise ValueError("PDF 或压缩包需单独上传；多选仅支持 JPEG/PNG 页面。")
        try:
            raw = b64decode(data, validate=True)
        except (Base64Error, ValueError) as error:
            raise ValueError("绘本文件数据无效。") from error
        total += len(raw)
        if not 0 < len(raw) <= MAX_FILE_BYTES or total > MAX_INPUT_BYTES:
            raise ValueError("单个文件上限 8 MiB，所有文件总上限 20 MiB。")
        if media in IMAGE_TYPES:
            pages.append(Page(_normalize(BytesIO(raw), IMAGE_TYPES[media], directory, index), ""))
        elif media == "application/pdf":
            pages = _pdf(raw, directory, read_text)
        elif media in ZIP_TYPES:
            pages = _archive(raw, directory)
        else:
            raise ValueError("绘本只支持 PDF、ZIP/CBZ、JPEG 或 PNG。")
    if sum(page.image.stat().st_size for page in pages) > MAX_IMAGE_BYTES:
        raise ValueError("标准化后的页图超过 20 MiB，请拆分绘本。")
    if read_text:
        missing = [i for i, page in enumerate(pages) if not page.text]
        if missing:
            for i, text in zip(missing, _ocr([pages[i].image for i in missing]), strict=True):
                pages[i] = Page(pages[i].image, text)
    return pages
