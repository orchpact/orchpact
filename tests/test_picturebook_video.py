"""Run the portable picture-book workflow with a real plugin wheel and offline model transport."""

from base64 import b64decode, b64encode
from importlib.util import find_spec
from io import BytesIO
import json
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from orchpact.compiler import compile_workflow
from orchpact.executor import ExecutionError, Executor
from orchpact.flowfile_reader import parse
from orchpact.plugins import PluginCatalog
from orchpact.store import PostgresStore
from orchpact.workspace_plugins import WorkspacePlugins

from pg_cluster import isolated_postgres
from plugin_fixture import installed_plugin


FLOW = Path(__file__).resolve().parents[1] / "tests/fixtures/workflows/picturebook-video/picturebook-video.orchflow"
SCRIPT = "1 | push-in | 小兔看见了红色的花。\n2 | fireflies | 蓝色的天空里亮起了萤火。"
NARRATION = "第 1 页\n小兔看见了红色的花。\n\n第 2 页\n蓝色的天空里亮起了萤火。"


def screenshot(color):
    from PIL import Image

    buf = BytesIO()
    Image.new("RGB", (48, 32), color).save(buf, "PNG")
    return {"media_type": "image/png", "data": b64encode(buf.getvalue()).decode("ascii")}


@unittest.skipUnless(find_spec("PIL") and shutil.which("ffmpeg") and shutil.which("ffprobe"),
                     "picture-book e2e requires Pillow, ffmpeg and ffprobe")
class PicturebookVideoTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        site = cls.enterClassContext(installed_plugin("picturebook-media"))
        model_site = cls.enterClassContext(installed_plugin("text-model"))
        cls.catalog = PluginCatalog(paths=[site, model_site])
        cls.catalog.get("picturebook-movie")
        from orchpact_picturebook_media.render import _voice

        try:
            _voice()
        except ValueError as error:
            raise unittest.SkipTest(str(error)) from error
        cls.store = PostgresStore(cls.enterClassContext(isolated_postgres()))
        cls.store.install()
        cls.definition = parse(FLOW.read_text(encoding="utf-8"))
        cls.program = compile_workflow(cls.definition)

    def setUp(self):
        self.identity = {"workspace_id": self.id(), "actor_id": "reader"}
        self.inputs = {"book": [screenshot("red"), screenshot("blue")]}
        self.engine = self.executor()
        connection = self.engine.models.configure(self.id(), endpoint="http://127.0.0.1:1/v1/chat/completions",
                                                  model="local-vision")
        self.engine.plugins.bind(self.id(), "writer", "text-model", definition=self.definition,
                                 configuration={"connection": connection["implementation_id"]})
        for alias, plugin in (("pages", "picturebook-pages"), ("script_check", "picturebook-script"),
                              ("movie", "picturebook-movie")):
            self.engine.plugins.bind(self.id(), alias, plugin, definition=self.definition)
        self.opener = self.enterContext(patch("orchpact.workspace_models.build_opener")).return_value

    def executor(self):
        return Executor(self.store, {}, plugins=WorkspacePlugins(self.store, self.catalog))

    def answer(self, script):
        reply = {"choices": [{"message": {"content": script}}]}
        self.opener.open.side_effect = lambda *args, **kwargs: BytesIO(json.dumps(reply).encode())

    def start(self):
        return self.engine.start(self.program, self.inputs, request_key="book", **self.identity)

    def correct(self, waiting, script, key):
        return self.engine.submit(waiting["run_id"], {"kind": "correct", "binding": waiting["binding"],
                                  "fields": {"script": script}}, channel="form", request_key=key, **self.identity)

    def test_ordered_page_pixels_reach_model_and_result_is_a_narrated_mp4(self):
        from PIL import Image

        self.answer(SCRIPT)
        done = self.start()
        self.assertEqual(done["status"], "completed")
        self.assertEqual(self.start(), done)
        self.opener.open.assert_called_once()
        request = self.opener.open.call_args.args[0]
        self.assertTrue(request.get_header("Idempotency-key"))
        content = json.loads(request.data)["messages"][1]["content"]
        self.assertEqual(json.loads(content[0]["text"])["count"], "2")
        urls = [part["image_url"]["url"] for part in content if part["type"] == "image_url"]
        self.assertEqual(len(urls), 2)
        for channel, url in zip((0, 2), urls):
            header, data = url.split(",", 1)
            self.assertEqual(header, "data:image/jpeg;base64")
            with Image.open(BytesIO(b64decode(data, validate=True))) as image:
                self.assertGreater(image.getpixel((10, 10))[channel], 250)
        result = done["result"]
        self.assertEqual(result["narration"], NARRATION)
        self.assertEqual(result["video"]["media_type"], "video/mp4")
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "story.mp4"
            path.write_bytes(b64decode(result["video"]["data"], validate=True))
            streams = json.loads(subprocess.check_output([
                "ffprobe", "-v", "error", "-show_entries", "stream=codec_name,duration", "-of", "json", str(path)
            ]))["streams"]
        self.assertEqual([stream["codec_name"] for stream in streams], ["h264", "aac"])
        self.assertGreater(float(streams[0]["duration"]), 1)
        self.assertAlmostEqual(float(streams[0]["duration"]), float(streams[1]["duration"]), delta=0.04)

    def test_correcting_incomplete_storyboard_reuses_vision_call_and_exact_wait(self):
        self.answer("1 | pan-left | 少了一页。")
        waiting = self.start()
        self.assertEqual(waiting["status"], "waiting")
        self.assertIn("2 页", waiting["candidate"]["payload"])
        self.engine = self.executor()
        self.assertEqual(self.start(), waiting)
        second = self.correct(waiting, "2 | rain | 页码写错了。\n1 | snow | 天黑啦。", "fix-one")
        self.assertEqual(second["status"], "waiting")
        self.assertNotEqual(waiting["binding"], second["binding"])
        self.assertEqual(self.correct(waiting, "2 | rain | 页码写错了。\n1 | snow | 天黑啦。", "fix-one"), second)
        with self.assertRaises(ExecutionError) as stale:
            self.correct(waiting, SCRIPT, "stale")
        self.assertEqual(stale.exception.code, "stale_binding")
        done = self.correct(second, SCRIPT, "fix-two")
        self.assertEqual(done["status"], "completed")
        self.assertEqual(done["result"]["narration"], NARRATION)
        self.assertEqual(self.correct(second, SCRIPT, "fix-two"), done)
        self.assertEqual(self.engine.get(done["run_id"], **self.identity), done)
        self.opener.open.assert_called_once()
        with self.store.transaction() as conn:
            receipts = conn.execute("SELECT completed, reserved_credits FROM orchpact_model_calls WHERE run_id=%s",
                                    (done["run_id"],)).fetchall()
        self.assertEqual(receipts, [{"completed": True, "reserved_credits": None}])
