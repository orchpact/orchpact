import json
import unittest
from pathlib import Path

from orchpact.compiler import CompileError, compile_workflow


DEFINITION = Path(__file__).resolve().parents[1] / 'tests/fixtures/workflows/report-assistant/workflow.json'


class SourceTrustBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.source = json.loads(DEFINITION.read_text(encoding='utf-8'))
        self.types = self.source['types']

    def test_text_model_can_emit_nested_text_records(self):
        self.types['Section'] = {'record': {'body': 'Text'}}
        self.types['Outline'] = {'record': {'abstract': 'NonemptyText', 'section': 'Section'}}
        self.types['Draft']['record']['outline'] = 'Outline'
        program = compile_workflow(self.source)
        self.assertEqual(program['types']['Outline'], self.types['Outline'])

    def test_text_model_cannot_produce_embedded_file_references(self):
        self.types['Attachment'] = {'record': {'body': 'Docx'}}
        self.types['Draft']['record']['attachment'] = 'Attachment'
        with self.assertRaisesRegex(CompileError, r'Draft\.attachment\.body: text model cannot produce Docx'):
            compile_workflow(self.source)

    def test_indirectly_recursive_model_record_rejected(self):
        self.types['Appendix'] = {'record': {'draft': 'Draft'}}
        self.types['Draft']['record']['appendix'] = 'Appendix'
        with self.assertRaisesRegex(CompileError, r'Draft\.appendix\.draft: recursive text model result'):
            compile_workflow(self.source)

    def test_plugin_cannot_issue_an_acceptance(self):
        self.source['resources']['word']['output'] = 'Accepted<WordCandidate>'
        with self.assertRaisesRegex(CompileError, r'resources\.word\.output.*Accepted<WordCandidate>'):
            compile_workflow(self.source)

    def test_plugin_cannot_hide_artifact_effect_within_a_record(self):
        self.types['Export'] = {'record': {'file': 'Docx'}}
        plugin = self.source['resources']['word']
        plugin['output'] = 'Export'
        plugin['effects'].remove('artifact.create')
        with self.assertRaisesRegex(CompileError, r'resources\.word.*artifact\.create'):
            compile_workflow(self.source)

    def test_policy_cannot_accept_any_candidate_or_an_old_candidate(self):
        policy = self.source['policies']['owner_confirmed']
        for key, weak in [('subject', 'latest'), ('require_current_candidate', False)]:
            with self.subTest(key=key):
                original = policy[key]
                policy[key] = weak
                with self.assertRaisesRegex(CompileError, 'exact current event subject'):
                    compile_workflow(self.source)
                policy[key] = original

    def test_interpreted_text_cannot_authorize_acceptance(self):
        self.source['review']['actions']['confirm']['via'].append('interpreted_text')
        with self.assertRaisesRegex(CompileError, 'explicit confirmation'):
            compile_workflow(self.source)
