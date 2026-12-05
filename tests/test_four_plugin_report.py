"""Exercise the same four independently installed distributions a workspace can bind."""

from base64 import b64decode
from hashlib import sha256
from pathlib import Path
from unittest import TestCase
from uuid import uuid4

import psycopg

from orchpact.app_http import PublishedAppAPI
from orchpact.applications import Applications
from orchpact.compiler import compile_workflow
from orchpact.executor import ExecutionError, Executor
from orchpact.flowfile_reader import parse
from orchpact.plugins import PluginCatalog
from orchpact.releases import Releases
from orchpact.store import PostgresStore
from orchpact.workspace_models import WorkspaceModels
from orchpact.workspace_plugins import WorkspacePlugins
from pg_cluster import isolated_postgres
from plugin_fixture import installed_plugin
from workspace_model_fixture import report_model


REPORT = Path(__file__).parent / 'fixtures/report-assistant/report-assistant.orchflow'


class FourPluginReportTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store = PostgresStore(cls.enterClassContext(isolated_postgres()))
        cls.store.install()
        locations = [cls.enterClassContext(installed_plugin(name)) for name in
                     ('text-model', 'field-rules', 'local-inbox', 'word-export')]
        cls.catalog = PluginCatalog(paths=locations)
        cls.server = cls.enterClassContext(report_model())
        cls.source = parse(REPORT.read_text())
        cls.program = compile_workflow(cls.source)

    def setUp(self):
        self.workspace = str(uuid4())
        self.owner = {'workspace_id': self.workspace, 'actor_id': 'report-owner'}
        self.models = WorkspaceModels(self.store)
        self.plugins = WorkspacePlugins(self.store, self.catalog)
        self.engine = self.restart()
        connection = self.models.configure(self.workspace, endpoint=self.server.endpoint, model='offline')
        self.bind('writer', 'text-model', {'connection': connection['implementation_id']})
        self.bind('check', 'nonempty-text', {'field': 'material'})
        self.bind('inbox', 'local-inbox', {})

    def restart(self):
        return Executor(self.store, {}, models=self.models, plugins=self.plugins)

    def bind(self, alias, provider, config):
        self.plugins.bind(self.workspace, alias, provider, configuration=config, definition=self.source)

    def bind_word(self, prefix):
        template = self.catalog.get('word-export').binding.invoke(
            prompt=None, args={'title': prefix + ' {{title}}', 'body': '{{body}}'})
        self.bind('word', 'word-template', {'template': template})

    def start(self, *, material, fmt, key):
        return self.engine.start_trial(self.source, {'topic': '离线验证', 'material': material, 'format': fmt},
                                       **self.owner, request_key=key, program_sha256=self.program['program_sha256'])

    def send(self, view, kind, key, **values):
        return self.engine.submit(view['run_id'], {'binding': view['binding'], 'kind': kind, 'fields': values},
                                  channel='explicit_confirmation' if kind == 'confirm' else 'form',
                                  request_key=key, **self.owner)

    def test_open_wait_channel_and_reference_are_immutable(self):
        wait = self.start(material=' ', fmt='text', key='open')
        with self.assertRaises(psycopg.errors.RaiseException), self.store.transaction() as conn:
            conn.execute("UPDATE orchpact_waits SET task=NULL WHERE run_id=%s AND wait_id=%s",
                         (wait['run_id'], wait['binding']['wait_id']))
        self.assertEqual(self.engine.get(wait['run_id'], **self.owner)['task'], wait['task'])

    def test_three_batches_recover_revise_and_deliver_the_exact_preview(self):
        self.bind_word('批次模板')
        for batch, fmt in enumerate(('text', 'docx', 'docx')):
            with self.subTest(batch=batch, fmt=fmt):
                calls = len(self.server.calls)
                initial = self.start(material='  ', fmt=fmt, key=f'begin-{batch}')
                self.assertEqual(len(self.server.calls), calls)
                self.assertEqual(initial['candidate']['source']['value']['issues'][0]['field'], 'material')
                self.assertEqual(initial['interaction']['actions'], ['supply'])
                self.assertIn(initial['binding']['wait_id'], initial['task']['reference'])
                self.engine = self.restart()
                self.assertEqual(self.engine.get(initial['run_id'], **self.owner), initial)
                supplied = self.send(initial, 'supply', f'supply-{batch}', material='本批核验事实')
                self.assertEqual(self.send(initial, 'supply', f'supply-{batch}', material='本批核验事实'), supplied)
                self.assertEqual(self.server.calls[-1][2]['material'], '本批核验事实')
                self.assertEqual(supplied['candidate']['tag'], fmt)
                revised = self.send(supplied, 'revise', f'edit-{batch}', note='补充里程碑')
                self.assertEqual(revised['candidate']['source']['derived_from'], supplied['binding']['source_revision'])
                self.assertEqual(self.server.calls[-1][2]['body'], supplied['candidate']['source']['value']['body'])
                self.assertEqual(self.server.calls[-1][2]['note'], '补充里程碑')
                self.assertNotEqual(revised['binding']['wait_id'], supplied['binding']['wait_id'])
                with self.assertRaises(ExecutionError) as stale:
                    self.send(supplied, 'confirm', f'stale-{batch}')
                self.assertEqual(stale.exception.code, 'stale_binding')
                if fmt == 'docx':
                    # Removing the renderer proves confirmation and replay deliver the saved bytes.
                    self.plugins.unbind(self.workspace, 'word')
                    self.assertEqual(sha256(b64decode(revised['candidate']['payload']['data'])).hexdigest(),
                                     revised['binding']['payload_sha256'])
                delivered = self.send(revised, 'confirm', f'confirm-{batch}')
                self.assertEqual(delivered, self.send(revised, 'confirm', f'confirm-{batch}'))
                self.assertEqual(delivered['status'], 'completed')
                self.assertEqual(delivered['candidate']['payload'], revised['candidate']['payload'])
                self.assertEqual(delivered['binding'], revised['binding'])
                self.assertEqual(len(self.server.calls) - calls, 2)
                if fmt == 'docx':
                    self.bind_word('批次模板')

    def test_missing_word_preflights_and_selected_trial_pins_template_and_view(self):
        calls = len(self.server.calls)
        with self.assertRaises(ExecutionError) as missing:
            self.start(material='依据', fmt='docx', key='missing')
        self.assertIn('word', str(missing.exception))
        self.assertEqual(len(self.server.calls), calls)
        text = self.start(material='依据', fmt='text', key='text')
        self.assertEqual(self.send(text, 'confirm', 'text-confirm')['status'], 'completed')
        self.bind_word('初版')
        chosen = self.start(material='相同材料', fmt='docx', key='chosen')
        releases = Releases(self.engine)
        self.bind_word('新版')
        calls = len(self.server.calls)
        release = releases.publish_trial(chosen['run_id'], self.program['program_sha256'], **self.owner,
                                         app_id='report-assistant')
        self.assertEqual(len(self.server.calls), calls)
        view = releases.get('report-assistant', release['version'], workspace_id=self.workspace)
        self.assertEqual(view['presentation'], self.source['presentation'])
        inputs = {'topic': '离线验证', 'material': '相同材料', 'format': 'docx'}
        live = releases.start('report-assistant', release['version'], inputs, **self.owner, request_key='released')
        self.assertEqual(live['candidate']['payload'], chosen['candidate']['payload'])
        latest = self.start(material='相同材料', fmt='docx', key='latest')
        self.assertNotEqual(latest['candidate']['payload'], live['candidate']['payload'])

    def test_independent_reviewer_channel_on_a_headless_published_app(self):
        apps = Applications(self.store, self.workspace, 'author', None)
        self.assertEqual(apps.list()['applications'], [])
        source = apps.import_file({'id': 'reviewed-report', 'document': REPORT.read_text()})['definition']
        for name in ('wait_word', 'wait_text'):
            interaction = source['workflows']['report@3']['nodes'][name]['AWAIT']['interaction']
            interaction.update(actor='reviewer', role='report_review')
        source['policies']['owner_confirmed']['actor'] = 'workspace.reviewer'
        effects = source['workflows']['report@3']['effects']['allow']
        effects.remove('accept.owner')
        effects.extend(['wait.reviewer', 'accept.reviewer'])
        program = compile_workflow(source)
        releases = Releases(self.engine)
        releases.publish(source, program['program_sha256'], workspace_id=self.workspace)
        public = PublishedAppAPI(releases, self.engine, workspace_id=self.workspace, app_id=None, form=None)
        path = '/api/apps/reviewed-report/v/1'
        meta = public.dispatch('GET', path, actor_id='reader')
        self.assertTrue(meta['uses_interactions'])
        pending = public.dispatch('POST', path + '/runs', {
            'inputs': {'topic': '独立审核', 'material': '事实', 'format': 'text'}, 'request_key': 'r'
        }, actor_id='reader')
        self.assertFalse(pending['can_act'])
        self.store.grant_role(self.workspace, 'reviewer', 'report_review')
        self.store.grant_role(self.workspace, 'reader', 'report_review')
        self.assertEqual(public.dispatch('GET', path + '/inbox', actor_id='reader')['items'], [])
        inbox = public.dispatch('GET', path + '/inbox', actor_id='reviewer')['items']
        self.assertEqual(len(inbox), 1)
        url = path + '/runs/' + pending['run_id']
        wait = public.dispatch('GET', url, actor_id='reviewer')
        self.assertIn('inbox=1', wait['task']['reference'])
        confirm = {'kind': 'confirm', 'binding': wait['binding'], 'fields': {}, 'request_key': 'approve'}
        with self.assertRaises(ExecutionError) as denied:
            public.dispatch('POST', url + '/confirm', confirm, actor_id='reader')
        self.assertEqual(denied.exception.code, 'wrong_actor')
        with self.assertRaises(ExecutionError) as hidden:
            self.engine.get(pending['run_id'], workspace_id='unrelated', actor_id='reviewer',
                            release=('reviewed-report', 1))
        self.assertEqual(hidden.exception.code, 'not_found')
        # A revoked channel cannot consume an existing event. Restoring the original grant can resume it.
        self.plugins.unbind(self.workspace, 'inbox')
        with self.assertRaises(ExecutionError) as revoked:
            public.dispatch('POST', url + '/confirm', confirm, actor_id='reviewer')
        self.assertEqual(revoked.exception.code, 'binding_unavailable')
        self.bind('inbox', 'local-inbox', {})
        public.dispatch('POST', url + '/confirm', confirm, actor_id='reviewer')
        delivered = public.dispatch('GET', url, actor_id='reader')
        self.assertEqual(delivered['status'], 'completed')
        self.assertEqual(delivered['acceptance']['actor_id'], 'reviewer')
