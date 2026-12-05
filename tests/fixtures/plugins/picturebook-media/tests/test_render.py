"""Exercise the offline speech-to-video path with small original illustrations."""

from array import array
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from PIL import Image, ImageChops, ImageDraw

from orchpact_picturebook_media.render import FPS, _canvas_size, _local_frames, _voice, render_video, valid_motion


class PicturebookVideo(unittest.TestCase):
    def test_script_and_art_must_have_the_same_length(self):
        with self.assertRaisesRegex(ValueError, "每页"):
            render_video([Path("page.jpg")], [], Path("book.mp4"))
        with self.assertRaisesRegex(ValueError, "动作"):
            render_video([Path("page.jpg")], ["抬起头。"], Path("book.mp4"), motions=["unknown"])

    def test_scoped_motion_accepts_only_bounded_page_percentages(self):
        for motion in ("sway@0,0,100,100", "ripple@0,50,100,50", "fireflies"):
            self.assertTrue(valid_motion(motion), motion)
        for motion in ("sway", "ripple@0,40,100,61", "sway@-1,5,2,2", "ripple@0,10,50,0"):
            self.assertFalse(valid_motion(motion), motion)

    def test_local_warps_move_ink_and_leave_text_above_the_region_still(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            page = Image.new("RGB", (128, 192), "white")
            ink = ImageDraw.Draw(page)
            for x in range(4, 128, 8):
                ink.line((x, 0, x + 8, 191), fill="black", width=3)
            ink.text((16, 12), "Story", fill="black")
            path = root / "portrait.jpg"
            page.save(path)
            width, height = _canvas_size([path], 2000)
            self.assertAlmostEqual(width / height, 2 / 3, delta=0.002)
            self.assertEqual(_canvas_size([path], 100), (392, 588))
            for kind in ("ripple", "sway"):
                _local_frames(path, (kind, (0, 50, 100, 50)), page.size, root, 11)
                with Image.open(root / "frame-00.jpg") as first, Image.open(root / "frame-10.jpg") as later:
                    diff = ImageChops.difference(first, later)
                    self.assertIsNone(diff.crop((0, 0, 128, 96)).getbbox())
                    self.assertIsNotNone(diff.crop((16, 110, 112, 180)).getbbox())
                    self.assertGreater(diff.getextrema()[0][1], 100)

    @unittest.skipUnless(shutil.which("ffprobe") and shutil.which("ffmpeg"), "FFmpeg unavailable")
    def test_two_narrated_pages_form_an_ordered_playable_movie(self):
        try:
            _voice()
        except ValueError as error:
            self.skipTest(str(error))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pages = []
            for index, (size, color) in enumerate([((100, 150), "red"), ((160, 96), "blue")]):
                art = Image.new("RGB", size, color)
                ImageDraw.Draw(art).ellipse((5, 8, 33, 40), fill="yellow")
                page = root / f"page-{index}.jpg"
                art.save(page)
                pages.append(page)
            video = root / "book.mp4"
            render_video(pages, ["小熊看见了太阳。", "天黑啦。"], video, motions=["ripple@0,0,80,80", "fireflies"])
            streams = json.loads(subprocess.check_output([
                "ffprobe", "-v", "error", "-show_entries", "stream=codec_name,duration", "-of", "json",
                str(video)]))["streams"]
            self.assertEqual([track["codec_name"] for track in streams], ["h264", "aac"])
            seconds = float(streams[0]["duration"])
            self.assertAlmostEqual(seconds, float(streams[1]["duration"]), delta=1 / FPS)
            # Sample central pixels of the first and last frames to check the page order.
            for offset, channel in [("0", 0), (str(seconds - 1.5 / FPS), 2)]:
                rgb = subprocess.check_output([
                    "ffmpeg", "-v", "error", "-ss", offset, "-i", str(video), "-vf", "crop=2:2",
                    "-frames:v", "1", "-pix_fmt", "rgb24", "-f", "rawvideo", "-"])
                self.assertGreater(rgb[channel], 200)
            samples = array("h", subprocess.check_output([
                "ffmpeg", "-v", "error", "-i", str(video), "-vn", "-f", "s16le", "-"]))
            self.assertGreater(max(samples), 500)
