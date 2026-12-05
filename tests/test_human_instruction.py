"""The same portable AWAIT instruction covers collection and independent review."""
from copy import deepcopy
from pathlib import Path
import unittest

from orchpact.bindings import OfflineBinding
from orchpact.compiler import compile_workflow
from orchpact.flowfile_reader import parse
from orchpact.flowfile_writer import render
from orchpact.machine import ExecutionError, drive, initialize, resume
from orchpact.review import ValidatedAction, validate_action
from orchpact.schema import CompileError
from orchpact.trial_sources import trial_document


WORKFLOW = '''orchflow 1
app intervention { entry = main@1 }
budget { payer = instance.original_payer scope = instance_and_descendants max_credits = 5 }
type Draft { record = { body = NonemptyText } }
type Candidate { tag = text source = Ref<Draft> payload = NonemptyText }
resource writer { kind = core.text effects = [model.writer] usage = tokens }
prompt compose = "保存材料"
review {
  actor = instance.owner
  subjects = [Candidate]
  bind = [instance_id, wait_id, candidate_id, source_revision, payload_sha256]
  actions = {
    send = { fields = { material = NonemptyText } label = "补件" via = [form] }
    approve = { fields = {} label = "通过" via = [explicit_confirmation] }
    send_back = { fields = { note = NonemptyText } label = "退回" via = [form] }
  }
}
policies { checked = { actor = workspace.reviewer event = review.approve
  subject = exact_event_subject require_current_candidate = true } }
flow main@1 {
  inputs = { text = NonemptyText }
  output = Accepted<Candidate>
  effects = { allow = [read.args, read.review_subject, model.writer, wait.owner, wait.reviewer, accept.reviewer] }
  entry = write
  node write { CALL writer(body = $in.text) prompt compose result { store = revision type = Draft }
    -> ask(draft = $out) }
  node ask(draft = Ref<Draft>) { AWAIT review { type = Candidate source = $draft payload = $draft.body }
    interaction { actor = owner actions = [send] label = "补交材料" } -> sent(event = $event) }
  node sent(event = Event<review>) { MATCH $event.action { send -> material(event = $event) } }
  node material(event = Event<review.send>) { CALL writer(body = $event.fields.material) prompt compose
    result { store = revision type = Draft } -> inspect(draft = $out) }
  node inspect(draft = Ref<Draft>) { AWAIT review { type = Candidate source = $draft payload = $draft.body }
    interaction { actor = reviewer role = operations actions = [approve, send_back] label = "审核材料" }
    -> decide(event = $event) }
  node decide(event = Event<review>) { MATCH $event.action {
    approve -> accept(event = $event) send_back -> ask(draft = $event.subject.source) } }
  node accept(event = Event<review.approve>) { ACCEPT $event.subject evidence $event policy checked
    -> finish(done = $accepted) }
  node finish(done = Accepted<Candidate>) { RETURN $done }
}
'''


class HumanInstructionTests(unittest.TestCase):
    def setUp(self):
        self.source = parse(WORKFLOW)
        self.flow = self.source['workflows']['main@1']
        self.nodes = self.flow['nodes']

    def test_published_and_reconstructed_trial_keep_exact_assignments_and_effects(self):
        program = compile_workflow(self.source)
        by_node = {row['node']: row for row in program['instructions']}
        self.assertEqual(by_node['ask']['operand']['interaction'], {'actor': 'owner', 'actions': ['send'], 'label': '补交材料'})
        self.assertEqual(by_node['inspect']['operand']['interaction'], {
            'actor': 'reviewer', 'role': 'operations', 'actions': ['approve', 'send_back'], 'label': '审核材料'})
        self.assertEqual(set(program['partitions']['main@1'][0]['effects']), set(self.flow['effects']['allow']))
        for source in (None, self.source):
            document = render(trial_document(source, program)['definition'])
            self.assertEqual(parse(document), self.source)
            self.assertEqual(compile_workflow(parse(document)), program)

    def test_bad_interaction_reports_its_node_and_field(self):
        original = self.nodes['inspect']['AWAIT']['interaction']
        for rule, field in [(dict(original, role='$in.role'), 'role'), (dict(original, label=' '), 'label'),
                            (dict(original, actor='owner'), 'role'), (dict(original, actor='anyone'), 'actor'),
                            ({k: v for k, v in original.items() if k != 'role'}, 'role'),
                            (dict(original, actions=['approve', 'approve']), 'actions'),
                            (dict(original, actions=['skip']), 'actions'), (dict(original, actions=[]), 'actions')]:
            with self.subTest(rule=rule), self.assertRaises(CompileError) as error:
                self.nodes['inspect']['AWAIT']['interaction'] = rule
                compile_workflow(self.source)
            self.assertIn('inspect.AWAIT.interaction.' + field, error.exception.diagnostic['source_path'])

    def test_match_requires_exactly_the_actions_offered_at_its_wait(self):
        cases = self.nodes['decide']['cases']
        for invalid in ({'approve': cases['approve']}, dict(cases, send=cases['send_back'])):
            with self.subTest(cases=invalid), self.assertRaises(CompileError) as error:
                self.nodes['decide']['cases'] = invalid
                compile_workflow(self.source)
            self.assertEqual(error.exception.diagnostic['node'], 'decide')

    def test_actor_and_effects_must_match_the_acceptance_contract(self):
        effects = self.flow['effects']['allow']
        for effect in ('wait.reviewer', 'accept.reviewer'):
            with self.subTest(effect=effect), self.assertRaisesRegex(CompileError, effect):
                self.flow['effects']['allow'] = [value for value in effects if value != effect]
                compile_workflow(self.source)
        self.flow['effects']['allow'] = effects + ['accept.owner']
        self.source['policies']['checked']['actor'] = 'instance.owner'
        with self.assertRaises(CompileError) as error:
            compile_workflow(self.source)
        self.assertEqual(error.exception.diagnostic['node'], 'accept')
        self.assertEqual(error.exception.diagnostic['field'], 'ACCEPT.policy')

    def test_checkpoint_enforces_compiled_assignment_and_exact_candidate(self):
        program = compile_workflow(self.source)
        state = initialize(program, {'text': '请补交证明'})
        bindings = {'writer': OfflineBinding('core.text', 'writer@1', lambda *, prompt, args: args)}
        drive(program, state, bindings, 'case1')
        owner_wait = deepcopy(state['wait'])

        def action(kind, fields, actor, channel, role=None):
            wait = state['wait']
            return validate_action(program['review'], dict(wait['binding'], owner_id='author', status='open',
                                   interaction=wait['interaction']),
                                   {'kind': kind, 'binding': wait['binding'], 'fields': fields},
                                   actor_id=actor, channel=channel, granted_role=role)

        wrong = ValidatedAction('approve', owner_wait['binding'], {}, 'author', 'explicit_confirmation')
        with self.assertRaisesRegex(ExecutionError, 'not offered'):
            resume(program, state, wrong)
        submit = action('send', {'material': '附件 A'}, 'author', 'form')
        tampered = deepcopy(state)
        tampered['wait']['interaction']['actor'] = 'reviewer'
        with self.assertRaisesRegex(ExecutionError, 'assignment'):
            resume(program, tampered, submit)
        resume(program, state, submit)
        drive(program, state, bindings, 'case1')
        review_wait = deepcopy(state['wait'])
        self.assertEqual(review_wait['interaction']['role'], 'operations')
        self.assertEqual(review_wait['candidate']['payload'], '附件 A')
        self.assertNotEqual(review_wait['binding'], owner_wait['binding'])
        with self.assertRaisesRegex(ExecutionError, 'another candidate'):
            resume(program, state, submit)
        resume(program, state, action('approve', {}, 'examiner', 'explicit_confirmation', 'operations'))
        self.assertEqual(state['event']['participant'], 'reviewer')
        acceptance, = drive(program, state, {}, 'case1')
        self.assertEqual(acceptance['actor_id'], 'examiner')
        self.assertEqual(acceptance['binding'], review_wait['binding'])
        self.assertEqual(state['result'], acceptance)

    def test_doc08_routes_only_the_approved_material_into_word(self):
        path = Path(__file__).resolve().parents[1] / 'tests/fixtures/workflows/doc08-review/doc08-review.orchflow'
        program = compile_workflow(parse(path.read_text(encoding='utf-8')))
        state = initialize(program, {'project': '演练项目'})
        rendered = []

        def word(*, prompt, args):
            rendered.append(args)
            return {'media_type': program['types']['Docx']['file_media'], 'data': 'V29yZA=='}

        bindings = {
            'writer': OfflineBinding('core.text', 'writer@1', lambda **kw: {'message': '请补交演练材料'}),
            'recovery_word': OfflineBinding('document.recovery.word@1', 'fixture@1', word),
        }

        def submit(kind, actor, fields, channel='form', role=None):
            wait = state['wait']
            action = validate_action(
                program['review'], dict(wait['binding'], status='open', owner_id='author', interaction=wait['interaction']),
                {'kind': kind, 'binding': wait['binding'], 'fields': fields},
                actor_id=actor, channel=channel, granted_role=role)
            resume(program, state, action)
            return drive(program, state, bindings, 'case08')

        drive(program, state, bindings, 'case08')
        submit('submit_material', 'author', {'material': '第一稿'})
        submit('return_material', 'reviewer', {'reason': '请补恢复用时'}, role='recovery_reviewer')
        self.assertEqual(state['wait']['candidate']['payload'], '请补恢复用时')
        final = '恢复用时 12 分钟。\n  证据 E-08'
        submit('submit_material', 'author', {'material': final})
        self.assertEqual(state['wait']['candidate']['payload'], final)
        self.assertEqual(rendered, [])
        accepted, = submit('approve', 'reviewer', {}, 'explicit_confirmation', 'recovery_reviewer')
        self.assertEqual(accepted['candidate']['payload'], final)
        self.assertEqual(rendered, [{'project': '演练项目', 'material': final}])
        self.assertEqual(state['status'], 'completed')
