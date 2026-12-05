"""Verify prompt edits at the provider boundary and across immutable report versions."""

from copy import deepcopy
from functools import partial
import json
from pathlib import Path
from runpy import run_path
import unittest

from orchpact.app_http import PublishedAppAPI, RequestError
from orchpact.canvas import CanvasAPI
from legacy_host import LegacyExecutor as Executor
from orchpact.releases import Releases
from orchpact.store import PostgresStore
from pg_cluster import isolated_postgres
from workspace_model_fixture import report_model


EXAMPLE = Path(__file__).resolve().parents[1] / "tests/fixtures/workflows/report-assistant"
INPUTS = {"topic": "试验报告", "material": "样本共三份。", "format": "text"}
EDITS = {"outline": "先按证据强弱分组。\n每组给出一个待核实事项。",
         "draft": "按提纲展开，并用材料中的数字支持结论。",
         "revise": "只调整审阅者点名的段落，保留其他措辞。"}


class PromptSnapshotTests(unittest.TestCase):
    def setUp(self):
        store = PostgresStore(self.enterContext(isolated_postgres(legacy_metering=True)))
        store.install()
        executor = Executor(store, {})
        self.remote = self.enterContext(report_model())
        source = json.loads((EXAMPLE / "workflow.json").read_bytes())
        author = run_path(str(EXAMPLE / "author_model.py"))["offline_author_model"]()
        canvas_api = CanvasAPI(source, executor, workspace_id=self.id(), actor_id="writer", author_model=author)
        public_api = PublishedAppAPI(Releases(executor), executor, workspace_id=self.id(), app_id="report-assistant",
                                     form=run_path(str(EXAMPLE / "application.py"))["report_form"])
        self.canvas = canvas_api.dispatch
        self.public = partial(public_api.dispatch, actor_id="reader")
        proposal = self.canvas("POST", "/api/parse", {"description": "先列提纲，再按提纲写报告", "definition": source})
        self.assertEqual(proposal["diagnostics"], [])
        self.original = proposal["definition"]
        self.canvas("POST", "/api/model", {"model": "offline", "endpoint": self.remote.endpoint})

    def revise(self, dispatch, base, preview, note):
        return dispatch("POST", f"{base}/{preview['run_id']}/actions", {
            "kind": "revise", "binding": preview["binding"], "fields": {"note": note}, "request_key": "revise-1",
        })

    def assert_call(self, index, stage, prompt, args):
        self.assertEqual(self.remote.calls[index][:3], (stage, "offline", args))
        system, user = self.remote.messages[index]
        self.assertEqual((system["role"], user["role"]), ("system", "user"))
        self.assertTrue(system["content"].startswith(prompt + "\n\n"), system["content"])
        self.assertEqual(json.loads(user["content"]), args)
        contract = json.loads(system["content"].split("\n宿主输出契约\n")[1].splitlines()[0])
        kind = "Outline" if stage == "outline" else "Draft"
        self.assertEqual(contract["output_type"], kind)
        self.assertEqual(contract["types"][kind], self.original["types"][kind])

    def assert_writing(self, offset, prompts):
        args = {k: INPUTS[k] for k in ("topic", "material")}
        self.assert_call(offset, "outline", prompts["outline"], args)
        outline = json.loads(self.remote.calls[offset][3])["points"]
        self.assert_call(offset + 1, "draft", prompts["draft"], {**args, "outline": outline})

    def assert_revision(self, index, prompt, preview, note):
        title = preview["candidate"]["source"]["value"]["title"]
        self.assert_call(index, "revise", prompt, {"body": preview["candidate"]["payload"], "title": title, "note": note})

    def test_compile_and_trial_use_edited_prompts_while_release_and_wait_use_originals(self):
        refs = {stage: self.original["workflows"][workflow]["nodes"][node]["CALL"]["prompt"]
                for stage, workflow, node in (("outline", "write@2", "outline"), ("draft", "write@2", "compose"),
                                              ("revise", "revise@2", "edit"))}
        original_prompts = {stage: self.original["prompts"][ref] for stage, ref in refs.items()}
        first = self.canvas("POST", "/api/compile", {"definition": self.original})["program_sha256"]
        release = self.canvas("POST", "/api/releases", {"definition": self.original, "program_sha256": first})
        route = f"/api/apps/report-assistant/v/{release['version']}/runs"
        waiting = self.public("POST", route, {"inputs": INPUTS, "request_key": "before-edit"})
        self.assert_writing(0, original_prompts)

        edited = deepcopy(self.original)
        for stage, ref in refs.items():
            edited["prompts"][ref] = EDITS[stage]
        with self.assertRaises(RequestError) as stale:
            self.canvas("POST", "/api/runs", {"definition": edited, "program_sha256": first, "inputs": INPUTS})
        self.assertEqual(stale.exception.status, 409)
        digest = self.canvas("POST", "/api/compile", {"definition": edited})["program_sha256"]
        self.assertNotEqual(digest, first)
        trial = self.canvas("POST", "/api/runs", {"definition": edited, "program_sha256": digest,
                                                 "inputs": INPUTS, "request_key": "trial"})
        self.assert_writing(2, EDITS)
        self.revise(self.canvas, "/api/runs", trial, "试运行修订")
        self.assert_revision(4, EDITS["revise"], trial, "试运行修订")
        self.assertEqual(self.canvas("GET", "/api/releases"), {"releases": [release]})

        # Only a separate author publication creates v2 in this disposable workspace.
        newer = self.canvas("POST", "/api/releases", {"definition": edited, "program_sha256": digest})
        self.assertEqual(newer["version"], release["version"] + 1)
        reopened = self.public("POST", route, {"inputs": INPUTS, "request_key": "after-edit"})
        self.assertNotEqual(reopened["run_id"], waiting["run_id"])
        self.assert_writing(5, original_prompts)
        self.assertEqual(self.public("GET", f"{route}/{waiting['run_id']}")["candidate"], waiting["candidate"])
        revised = self.revise(self.public, route, waiting, "早先预览的修改意见")
        self.assert_revision(7, original_prompts["revise"], waiting, "早先预览的修改意见")
        self.assertEqual(revised["candidate"]["source"]["derived_from"], waiting["binding"]["source_revision"])
        delivered = self.public("POST", f"{route}/{waiting['run_id']}/confirm", {
            "kind": "confirm", "binding": revised["binding"], "fields": {}, "request_key": "confirm-1",
        })
        self.assertEqual(delivered["candidate"], revised["candidate"])
        self.assertEqual(len(self.remote.messages), 8)
