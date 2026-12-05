"""Render normalized book pages and Mandarin narration with host-local tools."""

from collections.abc import Sequence
from math import exp, log, pi, sin, sqrt, tau
from pathlib import Path
import random
import re
import shutil
from statistics import median
import subprocess
import sys
from tempfile import TemporaryDirectory
import wave

from PIL import Image, ImageDraw, ImageOps

from orchpact.machine import MAX_FILE_BYTES


FPS = 25
MAX_SECONDS = 600
MAX_NARRATION_CHARS = 300
CAMERA = ("push-in", "pan-right", "pull-out", "pan-left")
ATMOSPHERE = ("rain", "snow", "fireflies")
MOTIONS = (*CAMERA, *ATMOSPHERE)
LOOP_FRAMES = 40


def _region_motion(name):
    if not isinstance(name, str):
        return None
    match = re.fullmatch(r"(sway|ripple)@([0-9]{1,3}),([0-9]{1,3}),([0-9]{1,3}),([0-9]{1,3})", name)
    if match:
        x, y, w, h = map(int, match.groups()[1:])
        if w > 0 and h > 0 and x + w <= 100 and y + h <= 100:
            return match[1], (x, y, w, h)
    return None


def valid_motion(name):
    return name in MOTIONS or _region_motion(name) is not None


def _run(command, *, stdin=None, cwd=None):
    try:
        return subprocess.run(command, input=stdin, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              check=True, timeout=180, cwd=cwd)
    except subprocess.TimeoutExpired as error:
        raise ValueError(f"{Path(command[0]).name} 处理超时。") from error
    except subprocess.CalledProcessError as error:
        detail = error.stderr.decode("utf-8", "replace").strip()[-500:]
        raise ValueError(f"{Path(command[0]).name} 处理失败。{detail}") from error


def _voice():
    if sys.platform == "darwin" and (say := shutil.which("say")):
        # say silently uses the default system voice when a name is unavailable.
        voices = _run([say, "-v", "?"]).stdout.decode("utf-8")
        mandarin = re.findall(r"^(.+?)\s+zh_CN\s+", voices, re.MULTILINE)
        if mandarin:
            voice = next((name for name in mandarin if name.startswith("Tingting")), mandarin[0])
            return [say, "-v", voice, "-r", "168", "--file-format=WAVE",
                    "--data-format=LEI16@22050", "-o"]
    if espeak := shutil.which("espeak-ng"):
        return [espeak, "-b", "1", "-v", "cmn", "-s", "155", "--stdin", "-w"]
    raise ValueError("请为 macOS 的 say 安装普通话语音，或安装带 cmn 语音的 espeak-ng。")


def _soundtrack(narrations, work):
    voice = _voice()
    frames = []
    total_frames = 0
    speech = work / "page.wav"
    with wave.open(str(work / "narration.wav"), "wb") as soundtrack:
        soundtrack.setparams((1, 2, 22050, 0, "NONE", "not compressed"))
        for index, text in enumerate(narrations):
            # Both speech engines recognize inline commands inside double brackets.
            spoken = text.replace("[", "［").replace("]", "］").strip()
            _run([*voice, str(speech)], stdin=spoken.encode("utf-8"))
            with wave.open(str(speech), "rb") as audio:
                rate = audio.getframerate()
                samples = audio.getnframes()
                if (audio.getnchannels() != 1 or audio.getsampwidth() != 2 or
                        samples <= 0 or not 8000 <= rate <= 48000):
                    raise ValueError(f"第 {index + 1} 页未能生成有效的单声道语音。")
                if index == 0:
                    soundtrack.setparams((1, 2, rate, 0, "NONE", "not compressed"))
                elif rate != soundtrack.getframerate():
                    raise ValueError("本地语音引擎在合成时更改了采样率。")
                # Leave a short breath at each page turn. Round cumulative boundaries
                # to video frames so even a long book stays synchronized throughout.
                lead = rate // 10
                needed = samples + lead + rate // 3
                length = (needed * FPS + rate - 1) // rate
                if total_frames + length > MAX_SECONDS * FPS:
                    raise ValueError(f"旁白总时长超过 {MAX_SECONDS // 60} 分钟，请缩短讲解稿。")
                data = audio.readframes(samples)
                if len(data) != 2 * samples:
                    raise ValueError(f"第 {index + 1} 页的旁白文件不完整。")
                end_sample = round((total_frames + length) * rate / FPS)
                tail = end_sample - round(total_frames * rate / FPS) - lead - samples
                soundtrack.writeframesraw(bytes(2 * lead) + data + bytes(2 * tail))
                frames.append(length)
                total_frames += length
    return frames


def _camera_filter(motion, frames, width, height):
    # The 8% matte keeps even the edges of a full-bleed page inside every shot.
    progress = f"(on/{max(1, frames - 1)})"
    zoom = {"pull-out": f"1.07-0.07*{progress}", "pan-left": "1.035", "pan-right": "1.035"}
    x = {"pan-left": f"(iw-iw/zoom)*(1-{progress})", "pan-right": f"(iw-iw/zoom)*{progress}"}
    return (f"scale={width * 2}:{height * 2}:force_original_aspect_ratio=decrease,"
            f"pad={width * 2 * 27 // 25}:{height * 2 * 27 // 25}:(ow-iw)/2:(oh-ih)/2:color=0x262626,"
            f"setsar=1,zoompan=z='{zoom.get(motion, f'1+0.07*{progress}')}':"
            f"x='{x.get(motion, '(iw-iw/zoom)/2')}':y='(ih-ih/zoom)/2':"
            f"d={frames}:s={width}x{height}:fps={FPS}")


def _particles(work, effect, width, height):
    """Paint a transparent, repeatable texture; translate it in FFmpeg over time."""
    path = work / f"{effect}.png"
    if path.exists():
        return path
    tile = Image.new("RGBA", (320, 240))
    draw = ImageDraw.Draw(tile)
    rng = random.Random(effect)
    for _ in range(13 if effect == "rain" else 8):
        x, y = rng.randrange(5, 306), rng.randrange(5, 222)
        if effect == "rain":
            draw.line((x + 3, y, x, y + rng.randrange(9, 17)), fill=(172, 199, 226, 120), width=1)
        elif effect == "snow":
            r = rng.randrange(1, 4)
            draw.ellipse((x-r, y-r, x+r, y+r), fill=(237, 245, 255, 170))
        else:
            for r, alpha in ((4, 35), (2, 110), (1, 205)):
                draw.ellipse((x-r, y-r, x+r, y+r), fill=(255, 226, 127, alpha))
    plate = Image.new("RGBA", (width + tile.width, height + tile.height))
    for y in range(0, plate.height, tile.height):
        for x in range(0, plate.width, tile.width):
            plate.paste(tile, (x, y))
    plate.save(path)
    return path


def _canvas_size(images, kbps):
    # Median in log space treats portrait and landscape spreads symmetrically.
    ratios = []
    for path in images:
        with Image.open(path, formats=("JPEG",)) as page:
            ratios.append(log(page.width / page.height))
    aspect = min(2.4, max(1 / 2.4, exp(median(ratios))))
    pixels = 1280 * 720
    if kbps < 200:
        pixels = 640 * 360
    elif kbps < 450:
        pixels = 960 * 540
    return 2 * round(sqrt(pixels * aspect) / 2), 2 * round(sqrt(pixels / aspect) / 2)


def _warp_patch(original, kind, phase):
    """Bilinearly interpolate source coordinates on a mesh with fixed borders."""
    w, h = original.size
    # Region edges always map to themselves, including when a region touches a page edge.
    amplitude = min(w * 0.07, h * 0.09, 21)
    xs = [round(i * w / min(16, w)) for i in range(min(16, w) + 1)]
    ys = [round(i * h / min(16, h)) for i in range(min(16, h) + 1)]
    points = {}
    for x in xs:
        for y in ys:
            u, v = x / w, y / h
            envelope = sin(pi * u) ** 2 * sin(pi * v) ** 2
            if kind == "sway":
                # The bottom acts as an anchor; the middle and upper leaves bend.
                dx = amplitude * (1 - v) * sin(phase - v * 1.4)
                dy = 0
            else:
                # Small vertical displacements travel across the water in shallow waves.
                dx = amplitude * 0.3 * sin(phase + tau * v)
                dy = amplitude * 0.55 * sin(phase + tau * (2.0 * v + 0.6 * u))
            points[x, y] = x + envelope * dx, y + envelope * dy
    mesh = []
    for top, bottom in zip(ys, ys[1:]):
        for left, right in zip(xs, xs[1:]):
            corners = [points[left, top], points[left, bottom], points[right, bottom], points[right, top]]
            mesh.append(((left, top, right, bottom), tuple(coord for corner in corners for coord in corner)))
    return original.transform(original.size, Image.Transform.MESH, mesh, Image.Resampling.BILINEAR)


def _local_frames(image, region, canvas_size, directory, count):
    kind, (x, y, w, h) = region
    with Image.open(image, formats=("JPEG",)) as source:
        page = ImageOps.contain(source.convert("RGB"), canvas_size, Image.Resampling.LANCZOS)
    # Coordinates are percentages of the actual page, before adding any letterbox.
    left = min(page.width - 1, round(x * page.width / 100))
    top = min(page.height - 1, round(y * page.height / 100))
    right = max(left + 1, round((x + w) * page.width / 100))
    bottom = max(top + 1, round((y + h) * page.height / 100))
    patch = page.crop((left, top, right, bottom))
    dx = (canvas_size[0] - page.width) // 2
    dy = (canvas_size[1] - page.height) // 2
    canvas = Image.new("RGB", canvas_size, "#262626")
    canvas.paste(page, (dx, dy))
    for i in range(count):
        frame = _warp_patch(patch, kind, tau * i / LOOP_FRAMES)
        canvas.paste(frame, (dx + left, dy + top))
        canvas.save(directory / f"frame-{i:02}.jpg", quality=92, subsampling=0)


def _shot(ffmpeg, image, motion, frames, width, height, kbps, work, output):
    inputs = ["-protocol_whitelist", "file", "-f", "image2", "-pattern_type", "none",
              "-c:v", "mjpeg", "-i", str(image)]
    local = _region_motion(motion)
    if local:
        # Cache one short periodic cycle per shot instead of warping the page for
        # every narrated frame. Each new shot overwrites the same bounded files.
        loop = work / "loop"
        loop.mkdir(exist_ok=True)
        count = min(LOOP_FRAMES, frames)
        _local_frames(image, local, (width, height), loop, count)
        inputs = ["-protocol_whitelist", "file", "-stream_loop", "-1", "-f", "image2",
                  "-framerate", str(FPS), "-c:v", "mjpeg", "-i", str(loop / "frame-%02d.jpg")]
        camera = "setsar=1"
    else:
        camera = _camera_filter(motion, frames, width, height)
    filters = ["-vf", camera]
    if motion in ATMOSPHERE:
        plate = _particles(work, motion, width, height)
        inputs += ["-i", str(plate)]
        movement = {"rain": ("-mod(32*t,320)", "-240+mod(195*t,240)"),
                    "snow": ("-150+22*sin(t*0.7)", "-240+mod(42*t,240)"),
                    "fireflies": ("-150+18*sin(t*0.9)", "-mod(12*t,240)")}
        x, y = movement[motion]
        filters = ["-filter_complex", f"[0:v]{camera}[page];[page][1:v]overlay=x='{x}':y='{y}'"]
    _run([ffmpeg, "-nostdin", "-v", "error", *inputs, *filters, "-frames:v", str(frames),
          "-an", "-c:v", "libx264", "-threads", "2", "-preset", "veryfast", "-crf", "23",
          "-maxrate", f"{kbps}k", "-bufsize", f"{max(16, kbps // 2)}k", "-pix_fmt", "yuv420p",
          "-map_metadata", "-1", str(output)])


def render_video(images: Sequence[Path], narrations: Sequence[str], output: Path, *,
                 motions: Sequence[str] | None = None) -> None:
    """Atomically write one H.264/AAC MP4 using one normalized JPEG per narration."""
    if not images or len(images) != len(narrations):
        raise ValueError("绘本的每页都需要一段对应的讲解。")
    if any(not isinstance(text, str) or not text.strip() or len(text) > MAX_NARRATION_CHARS
           for text in narrations):
        raise ValueError(f"每页讲解需要 1 至 {MAX_NARRATION_CHARS} 个字符。")
    if motions is None:
        motions = [CAMERA[i % len(CAMERA)] for i in range(len(images))]
    if len(motions) != len(images) or any(not valid_motion(motion) for motion in motions):
        raise ValueError("每页都需要一个支持的镜头动作。")
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise ValueError("需要安装含 libx264 和 AAC 编码器的 FFmpeg。")

    output = Path(output).resolve()
    with TemporaryDirectory(dir=output.parent) as tmp:
        work = Path(tmp)
        try:
            frames = _soundtrack(narrations, work)
        except (wave.Error, EOFError) as error:
            raise ValueError("本地语音引擎未生成可读取的 PCM 音频。") from error
        seconds = sum(frames) / FPS
        # Budget for the AAC track, container and per-shot H.264 rate-control buffers.
        kbps = min(2200, int((MAX_FILE_BYTES * 8 * 0.90 / 1000 - 48 * seconds)
                              / (seconds + 0.6 * len(frames))))
        width, height = _canvas_size(images, kbps)
        segments = []
        for i, (image, motion, length) in enumerate(zip(images, motions, frames, strict=True)):
            segment = f"shot-{i}.mp4"
            _shot(ffmpeg, image, motion, length, width, height, kbps, work, work / segment)
            segments.append(f"file '{segment}'\n")
        (work / "shots.txt").write_text("".join(segments), encoding="ascii")
        # The one continuous PCM track avoids per-segment AAC encoder delay at page turns.
        _run([ffmpeg, "-nostdin", "-v", "error", "-f", "concat", "-safe", "1", "-i", "shots.txt",
              "-i", "narration.wav", "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-c:a", "aac",
              "-b:a", "48k", "-map_metadata", "-1", "-movflags", "+faststart", "book.mp4"], cwd=work)
        video = work / "book.mp4"
        if video.stat().st_size > MAX_FILE_BYTES:
            raise ValueError("视频超过工作流的单文件大小限制，请缩短讲解稿。")
        video.replace(output)
