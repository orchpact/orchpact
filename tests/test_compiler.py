import json
import unittest
from copy import deepcopy
from pathlib import Path

from orchpact.compiler import CompileError, compile_workflow
from orchpact.review import ReviewError, validate_action


DEFINITION = Path(__file__).resolve().parents[1] / "tests/fixtures/workflows/report-assistant/workflow.json"


def edge(to, **args):
    return {"to": to, "args": args}


class ReportCompilerTests(unittest.TestCase):
    def setUp(self):
        self.source = json.loads(DEFINITION.read_text(encoding="utf-8"))
        self.flows = self.source["workflows"]
        self.nodes = self.flows["report@3"]["nodes"]

    def test_instruction_table_keeps_call_targets_and_review_contracts(self):
        program = compile_workflow(self.source)
        rows = program["instructions"]
        self.assertEqual({row["op"] for row in rows}, {"CALL", "MATCH", "AWAIT", "ACCEPT", "RETURN"})
        self.assertEqual(len({row["pc"] for row in rows}), len(rows))
        self.assertEqual(len(rows), sum(len(flow["nodes"]) for flow in self.flows.values()))
        by_node = {(row["workflow"], row["node"]): row for row in rows}
        for caller, callee, entry in [("start", "write@2", "compose"), ("rewrite", "revise@2", "edit")]:
            call = by_node["report@3", caller]
            self.assertEqual(call["callee_pc"], by_node[callee, entry]["pc"])
        self.assertEqual(program["review"], self.source["review"])
        self.assertEqual(program["resources"], self.source["resources"])
        self.assertEqual(program["policies"], self.source["policies"])
        self.assertRegex(program["program_sha256"], r"^[a-f0-9]{64}$")
        self.assertEqual(program, compile_workflow(json.loads(DEFINITION.read_bytes())))
        json.dumps(program, allow_nan=False)

    def test_input_partitions_retain_format_and_resource_bounds_across_shared_exit(self):
        program = compile_workflow(self.source)
        partitions = {p["inputs"]["format"]: p for p in program["partitions"]["report@3"]}
        self.assertEqual(set(partitions), {"text", "docx"})
        by_pc = {row["pc"]: row["node"] for row in program["instructions"]}
        for fmt, expected in [("text", "Accepted<TextCandidate>"), ("docx", "Accepted<WordCandidate>")]:
            p = partitions[fmt]
            self.assertEqual(p["output"], expected)
            visited = {by_pc[pc] for pc in p["pcs"]}
            self.assertTrue({"route", "rewrite", "accept", "done"} <= visited)
            self.assertEqual("render" in visited, fmt == "docx")
            for key in ("effects", "used_effects"):
                self.assertIn("model.writer", p[key])
                self.assertEqual("plugin.word" in p[key], fmt == "docx")
                self.assertEqual("artifact.create" in p[key], fmt == "docx")
            self.assertEqual("word" in p["required_resources"], fmt == "docx")

    def test_parent_declaration_cannot_cover_undeclared_child_effect(self):
        self.flows["write@2"]["effects"]["allow"].remove("model.writer")
        with self.assertRaises(CompileError) as failure:
            compile_workflow(self.source)
        self.assertIn("write@2", str(failure.exception))
        self.assertIn("model.writer", str(failure.exception))

    def test_callee_declared_ceiling_must_fit_caller_even_if_unused(self):
        self.flows["revise@2"]["effects"]["allow"].append("artifact.create")
        with self.assertRaises(CompileError) as failure:
            compile_workflow(self.source)
        self.assertIn("report@3", str(failure.exception))
        self.assertIn("artifact.create", str(failure.exception))

    def test_word_effect_cannot_escape_its_input_partition(self):
        self.flows["report@3"]["effects"]["when"] = {"format=text": ["plugin.word", "artifact.create"]}
        with self.assertRaises(CompileError) as failure:
            compile_workflow(self.source)
        self.assertIn("report@3", str(failure.exception))
        self.assertRegex(str(failure.exception), r"artifact\.create|plugin\.word")

    def test_docx_branch_miswired_to_text_reports_a_full_path(self):
        self.nodes["choose"]["cases"]["docx"] = edge("wait_text", draft="$draft")
        with self.assertRaises(CompileError) as failure:
            compile_workflow(self.source)
        diagnostic = str(failure.exception)
        for clue in ("docx", "choose", "wait_text", "Accepted<WordCandidate>", "Accepted<TextCandidate>"):
            self.assertIn(clue, diagnostic)

    def test_revision_uses_event_draft_even_when_another_real_draft_has_the_right_type(self):
        self.nodes["route"]["cases"]["revise"] = edge("make_another_draft", event="$event")
        self.nodes["make_another_draft"] = {
            "params": {"event": "Event<review.revise>"},
            "CALL": {"target": "write@2", "args": {"topic": "$in.topic", "material": "$in.material"}},
            "next": edge("rewrite", event="$event", other="$out"),
        }
        self.nodes["rewrite"]["params"]["other"] = "Ref<Draft>"
        compile_workflow(self.source)
        self.nodes["rewrite"]["CALL"]["args"]["original"] = "$other"
        with self.assertRaises(CompileError):
            compile_workflow(self.source)

    def test_revision_feedback_is_bound_to_the_same_event(self):
        self.nodes["rewrite"]["CALL"]["args"]["note"] = "$in.topic"
        with self.assertRaises(CompileError):
            compile_workflow(self.source)

    def test_revision_keeps_the_origin_of_the_immutable_draft(self):
        del self.flows["revise@2"]["nodes"]["edit"]["CALL"]["result"]["derived_from"]
        with self.assertRaises(CompileError):
            compile_workflow(self.source)

    def test_reentering_a_subflow_node_does_not_revalidate_an_older_input_event(self):
        # The same edit node sees identical ports before and after a second wait.
        # Only the relationship between the active event and the frame inputs changes.
        self.flows["edit_once@1"] = deepcopy(self.flows["revise@2"])
        flow = self.flows["revise@2"]
        flow["effects"]["allow"].append("wait.owner")
        flow["nodes"]["edit"] = {
            "CALL": {"target": "edit_once@1", "args": {"original": "$in.original", "note": "$in.note"}},
            "next": edge("check", draft="$out"),
        }
        flow["nodes"]["check"] = {
            "params": {"draft": "Ref<Draft>"},
            "AWAIT": self.nodes["wait_text"]["AWAIT"],
            "next": edge("decision", event="$event", draft="$draft"),
        }
        flow["nodes"]["decision"] = {
            "params": {"event": "Event<review>", "draft": "Ref<Draft>"},
            "MATCH": "$event.action",
            "cases": {"revise": edge("done", result="$draft"), "confirm": edge("done", result="$draft")},
        }
        compile_workflow(self.source)
        flow["nodes"]["decision"]["cases"]["revise"] = edge("edit")
        with self.assertRaises(CompileError):
            compile_workflow(self.source)

    def test_revise_event_cannot_authorize_acceptance_of_its_own_subject(self):
        self.nodes["route"]["cases"]["revise"] = edge("accept", event="$event")
        self.nodes["accept"]["params"]["event"] = "Event<review>"
        with self.assertRaises(CompileError):
            compile_workflow(self.source)

    def test_one_confirmation_cannot_authorize_two_successive_accepts(self):
        self.nodes["second_accept"] = deepcopy(self.nodes["accept"])
        self.nodes["accept"]["next"] = edge("second_accept", event="$event")
        with self.assertRaises(CompileError):
            compile_workflow(self.source)

    def test_compiled_await_contract_validates_the_preview_the_user_actually_saw(self):
        self.source["review"]["bind"].reverse()
        program = compile_workflow(self.source)
        await_word = next(r for r in program["instructions"] if r["node"] == "wait_word")
        self.assertEqual(await_word["op"], "AWAIT")
        form = program[await_word["operand"]["form"]]
        binding = {"instance_id": "r1", "wait_id": "w2", "candidate_id": "c2",
                   "source_revision": 2, "payload_sha256": "a" * 64}
        wait = {**binding, "status": "open", "owner_id": "owner"}
        action = {"kind": "confirm", "binding": binding, "fields": {}}
        event = validate_action(form, wait, action, actor_id="owner", channel="explicit_confirmation")
        self.assertEqual(event.binding, binding)
        action["binding"] = {**binding, "wait_id": "w1", "candidate_id": "c1", "source_revision": 1}
        with self.assertRaises(ReviewError) as failure:
            validate_action(form, wait, action, actor_id="owner", channel="explicit_confirmation")
        self.assertEqual(failure.exception.code, "stale_binding")

    def test_confirm_cannot_pair_evidence_and_candidate_from_two_text_previews(self):
        # Both waits preview the very same revision and text. Only their event identities differ.
        self.nodes["wait_text"]["next"] = edge("preview_again", draft="$draft", first="$event")
        self.nodes["preview_again"] = {
            "params": {"draft": "Ref<Draft>", "first": "Event<review>"},
            "AWAIT": self.nodes["wait_text"]["AWAIT"],
            "next": edge("second_action", first="$first", second="$event"),
        }
        self.nodes["second_action"] = {
            "params": {"first": "Event<review>", "second": "Event<review>"},
            "MATCH": "$second.action",
            "cases": {
                "revise": edge("rewrite", event="$second"),
                "confirm": edge("first_action", first="$first", second="$second"),
            },
        }
        self.nodes["first_action"] = {
            "params": {"first": "Event<review>", "second": "Event<review.confirm>"},
            "MATCH": "$first.action",
            "cases": {
                "revise": edge("accept", event="$second"),
                "confirm": edge("paired", first="$first", second="$second"),
            },
        }
        self.nodes["paired"] = {
            "params": {"first": "Event<review.confirm>", "second": "Event<review.confirm>"},
            "ACCEPT": {"candidate": "$second.subject", "evidence": "$second", "policy": "owner_confirmed"},
            "next": edge("done", result="$accepted"),
        }
        compile_workflow(self.source)
        self.nodes["paired"]["ACCEPT"]["candidate"] = "$first.subject"
        with self.assertRaises(CompileError):
            compile_workflow(self.source)

    def test_application_choice_between_two_valid_title_sources_compiles(self):
        self.nodes["render"]["CALL"]["args"]["title"] = "$in.topic"
        program = compile_workflow(self.source)
        row = next(r for r in program["instructions"] if r["workflow"] == "report@3" and r["node"] == "render")
        self.assertEqual(row["operand"]["args"]["title"], "$in.topic")

    def test_missing_named_port_is_invalid(self):
        del self.nodes["render"]["next"]["args"]["file"]
        with self.assertRaises(CompileError):
            compile_workflow(self.source)

    def test_unhandled_input_format_is_invalid(self):
        del self.nodes["choose"]["cases"]["docx"]
        with self.assertRaises(CompileError):
            compile_workflow(self.source)

    def test_recursive_subworkflow_is_invalid(self):
        self.flows["write@2"]["nodes"]["compose"]["CALL"] = {
            "target": "write@2", "args": {"topic": "$in.topic", "material": "$in.material"}
        }
        with self.assertRaises(CompileError):
            compile_workflow(self.source)

    def test_cycle_without_a_wait_is_invalid(self):
        self.nodes["choose"]["cases"]["text"] = edge("choose", draft="$draft")
        with self.assertRaises(CompileError):
            compile_workflow(self.source)


if __name__ == "__main__":
    unittest.main()
