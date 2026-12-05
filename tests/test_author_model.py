"""The sample parser uses ordinary text input and never calls an external model in tests."""

from copy import deepcopy
import json
from pathlib import Path
from runpy import run_path
import unittest

from orchpact.compiler import compile_workflow
from orchpact.machine import drive, initialize


EXAMPLE = Path(__file__).resolve().parents[1] / "tests/fixtures/workflows/report-assistant"
ADAPTER = run_path(str(EXAMPLE / "author_model.py"))
SOURCE = json.loads((EXAMPLE / "workflow.json").read_text(encoding="utf-8"))


def translate(description, source=None):
    args = {"description": description, "baseline": SOURCE,
            "definition": SOURCE if source is None else source, "plugins": {}}
    return json.loads(ADAPTER["offline_author_model"]().invoke(prompt="return JSON", args=args))


class OfflineAuthorTests(unittest.TestCase):
    def test_natural_text_only_request_changes_graph_and_runs_to_preview(self):
        definition = translate("根据主题和材料写报告，只交付纯文本。用户预览后可以要求修改，确认后交付。")
        flow = definition["workflows"]["report@3"]
        self.assertEqual(set(flow["nodes"]["choose"]["cases"]), {"text"})
        self.assertNotIn("render", flow["nodes"])
        self.assertNotIn("wait_word", flow["nodes"])
        program = compile_workflow(definition)
        self.assertEqual(program["partitions"]["report@3"][0]["required_resources"], ["writer"])
        state = initialize(program, {"topic": "周报", "material": "项目已进入测试"})
        bindings = run_path(str(EXAMPLE / "offline_bindings.py"))["offline_bindings"]()
        drive(program, state, bindings, "test-report")
        self.assertEqual(state["wait"]["candidate"]["payload"], "周报\n项目已进入测试")

    def test_edited_prompt_text_does_not_change_the_offline_output_ports(self):
        source = translate("先列提纲，再按提纲写报告")
        nodes = source["workflows"]["write@2"]["nodes"]
        source["prompts"][nodes["outline"]["CALL"]["prompt"]] = "归纳资料中的三个问题，每行一个。"
        source["prompts"][nodes["compose"]["CALL"]["prompt"]] = "列出报告提纲里的关键问题并分析。"
        program = compile_workflow(source)
        state = initialize(program, {"topic": "评审", "material": "试点已启动", "format": "text"})
        bindings = run_path(str(EXAMPLE / "offline_bindings.py"))["offline_bindings"]()
        drive(program, state, bindings, "test-edited-prompts")
        self.assertEqual(state["wait"]["candidate"]["payload"], "一、评审的进展\n二、材料中的证据\n三、待核实事项\n试点已启动")

    def test_restore_word_branch_and_change_port_without_losing_other_author_edits(self):
        edited = deepcopy(SOURCE)
        # Swap two compatible input wires independently of the format and title request.
        args = edited["workflows"]["report@3"]["nodes"]["start"]["CALL"]["args"]
        args["topic"], args["material"] = args["material"], args["topic"]
        text_only = translate("只生成文本，不使用 Word", edited)
        both = translate("恢复文本和 Word 两种格式，Word 标题使用报告主题。", text_only)
        flow = both["workflows"]["report@3"]
        self.assertEqual(flow["nodes"]["render"]["CALL"]["args"]["title"], "$in.topic")
        self.assertEqual(flow["nodes"]["start"]["CALL"]["args"], args)
        self.assertEqual([p["inputs"] for p in compile_workflow(both)["partitions"]["report@3"]],
                         [{"format": "text"}, {"format": "docx"}])
        draft = translate("Word 文档的标题沿用草稿的标题。", both)
        self.assertEqual(draft["workflows"]["report@3"]["nodes"]["render"]["CALL"]["args"]["title"], "$draft.title")
        self.assertNotIn("render", text_only["workflows"]["report@3"]["nodes"])
        self.assertIn("render", edited["workflows"]["report@3"]["nodes"])

    def test_unsupported_or_conflicting_request_does_not_fall_back_to_a_report(self):
        for text in ("生成报告并上传 FTP", "预览报告并插入视频", "只生成文本，只交付 Word", "先交付再确认", "无需确认直接交付"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                translate(text)
