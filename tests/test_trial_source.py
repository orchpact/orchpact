"""The selected trial owns its exact source; old snapshots can prove an equivalent document."""

from copy import deepcopy
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import psycopg

from orchpact.compiler import compile_workflow
from orchpact.executor import ExecutionError
from legacy_host import LegacyExecutor as Executor
from orchpact.store import PostgresStore
from orchpact.trial_sources import trial_document
from pg_cluster import isolated_postgres


EXAMPLES = Path(__file__).resolve().parents[1] / 'tests/fixtures/workflows'
ECHO = {
    'format': 'orchpact.v1', 'application': {'id': 'echo', 'entry': 'echo@1'},
    'budget': {'payer': 'instance.original_payer', 'scope': 'instance_and_descendants', 'max_credits': 1},
    'resources': {}, 'types': {}, 'prompts': {},
    'workflows': {'echo@1': {'inputs': {'text': 'NonemptyText'}, 'output': 'NonemptyText',
                            'effects': {'allow': ['read.args']}, 'entry': 'done',
                            'nodes': {'done': {'params': {}, 'RETURN': '$in.text'}}}},
}


class TrialReconstructionTests(unittest.TestCase):
    def test_both_original_examples_reconstruct_from_the_program_alone(self):
        for app in ('meeting-actions', 'report-assistant'):
            with self.subTest(app=app):
                source = json.loads((EXAMPLES / app / 'workflow.json').read_bytes())
                program = compile_workflow(source)
                recovered = trial_document(None, program)
                self.assertEqual(recovered, {'source_kind': 'reconstructed', 'definition': source,
                                             'program_sha256': program['program_sha256']})

    def test_mismatched_program_is_rejected_even_if_its_claimed_digest_matches(self):
        program = compile_workflow(ECHO)
        program['partitions']['echo@1'][0]['required_resources'] = ['wrong']
        for source in (ECHO, None):
            with self.subTest(has_source=source is not None), self.assertRaises(ExecutionError) as denied:
                trial_document(source, program)
            self.assertEqual(denied.exception.code, 'source_unavailable')


class FrozenTrialSourceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store = PostgresStore(cls.enterClassContext(isolated_postgres()))
        cls.store.install()

    def setUp(self):
        self.identity = {'workspace_id': self.id(), 'actor_id': 'author'}
        self.app = ECHO['application']['id']
        self.source = deepcopy(ECHO)
        self.program = compile_workflow(self.source)
        self.digest = self.program['program_sha256']
        self.executor = Executor(self.store, {})

    def test_first_start_owns_the_exact_source_even_on_idempotent_retry(self):
        def start():
            return self.executor.start_trial(self.source, {'text': 'private user input'}, program_sha256=self.digest,
                                             request_key='start', **self.identity)

        run = start()
        # Empty and missing ports produce identical instructions, but different sources.
        del self.source['workflows']['echo@1']['nodes']['done']['params']
        self.assertEqual(self.digest, compile_workflow(self.source)['program_sha256'])
        self.assertEqual(start(), run)
        self.executor = Executor(self.store, {})
        artifact = self.executor.trial_source(run['run_id'], app_id=self.app, **self.identity)
        self.assertEqual(artifact, {'definition': ECHO, 'program_sha256': self.digest, 'source_kind': 'frozen'})
        self.assertNotIn('private user input', json.dumps(artifact))
        with self.assertRaises(psycopg.errors.RaiseException), self.store.transaction() as conn:
            conn.execute('UPDATE orchpact_runs SET trial_source=NULL WHERE run_id=%s', (run['run_id'],))

    def test_stale_compilation_never_reaches_resource_resolution_or_creates_a_run(self):
        self.source['prompts']['later'] = 'changed'
        with patch.object(self.executor, '_available', side_effect=AssertionError('resolved a provider')):
            with self.assertRaises(ExecutionError) as denied:
                self.executor.start_trial(self.source, {'text': 'trial'}, program_sha256=self.digest, **self.identity)
        self.assertEqual(denied.exception.code, 'stale_compilation')
        self.assertEqual(self.executor.trial_history(app_id=self.app, **self.identity)['runs'], [])

    def test_old_run_reconstructs_only_for_its_owner_app_and_workspace(self):
        legacy = self.executor.start(self.program, {'text': 'legacy trial'}, **self.identity)
        run_id = legacy['run_id']
        recovered = self.executor.trial_source(run_id, app_id=self.app, **self.identity)
        self.assertEqual(recovered['source_kind'], 'reconstructed')
        self.assertEqual(compile_workflow(recovered['definition']), self.program)
        scope = {**self.identity, 'app_id': self.app}
        for wrong in ({'workspace_id': 'other'}, {'actor_id': 'other'}, {'app_id': 'another-app'}):
            with self.subTest(wrong=wrong), self.assertRaises(ExecutionError) as denied:
                self.executor.trial_source(run_id, **(scope | wrong))
            self.assertEqual(denied.exception.code, 'not_found')
        with self.store.transaction() as conn:
            self.store.publish(conn, self.identity['workspace_id'], self.program, bindings={})
        published = self.executor.start_published(self.app, 1, {'text': 'reader'}, **self.identity)
        with self.assertRaises(ExecutionError) as denied:
            self.executor.trial_source(published['run_id'], **scope)
        self.assertEqual(denied.exception.code, 'not_found')
