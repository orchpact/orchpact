import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import {
  connectPorts,
  edgeId,
  graphFor,
  referenceOptions,
  setCallArg,
  setCallPrompt,
  setEdgeArg,
  setTarget,
  insertCallOnEdge,
  removeCallOnEdge,
  canRemoveCallOnEdge,
  canDrawDraft,
} from '../src/graph.mjs';

const sample = JSON.parse(
  readFileSync(new URL('../../tests/fixtures/workflows/report-assistant/workflow.json', import.meta.url)),
);
const workflow = sample.application.entry;
const branch = { workflow, node: 'choose', branch: 'docx' };
const nodes = (def) => def.workflows[workflow].nodes;

function wire(def, from, branch, ref, to, role, port) {
  const graph = graphFor(def, workflow);
  const source = graph.nodes.find((n) => n.id === from),
    target = graph.nodes.find((n) => n.id === to);
  const sourceHandle = source.data.outputs.find((o) => o.ref === ref && o.branch === branch).handle;
  const targetHandle = target.data.inputs.find((i) => i.role === role && i.name === port).handle;
  return connectPorts(def, workflow, { source: from, sourceHandle, target: to, targetHandle });
}

test('draw the three instruction graphs and resolve visible calls to their declared implementations', () => {
  const parent = graphFor(sample, workflow);
  assert.equal(parent.nodes.length, 9);
  assert.equal(parent.edges.length, 10);
  assert.deepEqual(
    parent.nodes
      .filter((n) => n.data.kind === 'subflow')
      .map((n) => n.data.target)
      .sort(),
    ['revise@2', 'write@2'],
  );
  const word = parent.nodes.find((n) => n.data.kind === 'plugin');
  assert.equal(word.data.target, 'word');
  assert.deepEqual(
    word.data.inputs.map((i) => [i.role, i.name, i.type]),
    [
      ['parameter', 'draft', 'Ref<Draft>'],
      ['argument', 'title', 'NonemptyText'],
      ['argument', 'body', 'NonemptyText'],
    ],
  );
  for (const child of ['write@2', 'revise@2']) {
    const childGraph = graphFor(sample, child);
    assert.equal(childGraph.nodes.find((n) => n.data.kind === 'model').data.target, 'writer');
    assert.deepEqual(
      childGraph.edges.map((e) => e.data.args),
      [{ result: '$out' }],
    );
  }
});

test('reconnecting a branch changes only its destination and preserves diagnostic identity', () => {
  const edge = graphFor(sample, workflow).edges.find((e) => e.id === edgeId(branch));
  const wrong = connectPorts(sample, workflow, {
    source: edge.source,
    sourceHandle: edge.sourceHandle,
    target: 'wait_text',
    targetHandle: 'enter',
  });
  assert.deepEqual(nodes(wrong).choose.cases.docx, { to: 'wait_text', args: { draft: '$draft' } });
  assert.equal(nodes(sample).choose.cases.docx.to, 'render');
  assert.deepEqual(nodes(wrong).choose.cases.text, nodes(sample).choose.cases.text);
  assert.equal(graphFor(wrong, workflow).edges.find((e) => e.id === edge.id).target, 'wait_text');
  assert.deepEqual(setTarget(wrong, branch, 'render'), sample);
  assert.equal(edgeId({ ...branch, port: 'draft' }), edge.id);
});

test('connecting a value to a named input replaces one binding while retaining the other inputs', () => {
  const bad = wire(sample, 'render', null, '$draft', 'wait_word', 'parameter', 'file');
  assert.deepEqual(nodes(bad).render.next.args, { draft: '$draft', file: '$draft' });
  assert.deepEqual(wire(bad, 'render', null, '$out', 'wait_word', 'parameter', 'file'), sample);
  assert.throws(() => setEdgeArg(sample, branch, 'missing', '$out'), /端口/);
});

test('dragging to Word arguments writes expressions in scope at render rather than in its predecessor', () => {
  const rebased = wire(sample, 'choose', 'docx', '$draft.body', 'render', 'argument', 'title');
  assert.deepEqual(nodes(rebased).render.CALL.args, { title: '$draft.body', body: '$draft.body' });
  const inputTitle = wire(sample, 'choose', 'docx', '$in.topic', 'render', 'argument', 'title');
  assert.deepEqual(nodes(inputTitle).render.CALL.args, { title: '$in.topic', body: '$draft.body' });
  assert.deepEqual(setCallArg(inputTitle, workflow, 'render', 'title', '$draft.title'), sample);
});

test('editing a model prompt updates its draft text verbatim while keeping the selected reference', () => {
  const input = '先核对证据。\n\n  保留输入顺序。';
  const edited = setCallPrompt(sample, 'write@2', 'compose', input);
  assert.deepEqual(edited, { ...sample, prompts: { ...sample.prompts, write: input } });
  assert.notEqual(edited.prompts.write, sample.prompts.write);
  assert.equal(setCallPrompt(edited, 'write@2', 'compose', input), edited);
  assert.equal(setCallPrompt(edited, 'write@2', 'compose', ' ').prompts.write, ' ');
  for (const node of ['render', 'start', 'wait_text']) {
    assert.throws(() => setCallPrompt(sample, workflow, node, input), /文本模型/);
  }
});

test('a shared prompt splits only for the edited node, preserving other flows and occupied names', () => {
  const def = structuredClone(sample);
  def.workflows['revise@2'].nodes.edit.CALL.prompt = 'write';
  def.prompts.prompt_compose = 'reserved';
  const node = def.workflows['write@2'].nodes.compose;
  def.workflows['write@2'].nodes.also_write = { ...node, CALL: { ...node.CALL, prompt: 'prompt_compose_2' } };
  const edited = setCallPrompt(def, 'write@2', 'compose', '本节点新任务');
  const name = edited.workflows['write@2'].nodes.compose.CALL.prompt;
  assert.equal(name, 'prompt_compose_3');
  assert.equal(edited.prompts[name], '本节点新任务');
  assert.equal(edited.prompts.write, sample.prompts.write);
  assert.equal(edited.workflows['revise@2'].nodes.edit.CALL.prompt, 'write');
  assert.equal(node.CALL.prompt, 'write');
  assert.equal(setCallPrompt(edited, 'write@2', 'compose', '继续修改').workflows['write@2'].nodes.compose.CALL.prompt, name);
});

test('a missing prompt can be supplied for the selected node even with inherited property names', () => {
  const def = structuredClone(sample);
  delete def.workflows['write@2'].nodes.compose.CALL.prompt;
  const edited = setCallPrompt(def, 'write@2', 'compose', '先分析材料');
  const newName = edited.workflows['write@2'].nodes.compose.CALL.prompt;
  assert.equal(edited.prompts[newName], '先分析材料');
  def.workflows['write@2'].nodes.compose.CALL.prompt = '__proto__';
  const repaired = setCallPrompt(def, 'write@2', 'compose', '检查证据');
  assert.equal(repaired.workflows['write@2'].nodes.compose.CALL.prompt, '__proto__');
  assert.ok(Object.hasOwn(repaired.prompts, '__proto__'));
  assert.equal(repaired.prompts.__proto__, '检查证据');
});

test('binding a call argument at a join preserves the value on every other entering branch', () => {
  const shared = setTarget(sample, { ...branch, branch: 'text' }, 'render');
  const edited = wire(shared, 'choose', 'docx', '$draft.body', 'render', 'argument', 'title');
  assert.equal(nodes(edited).render.CALL.args.title, '$arg_title');
  assert.equal(nodes(edited).render.params.arg_title, 'NonemptyText');
  assert.equal(nodes(edited).choose.cases.docx.args.arg_title, '$draft.body');
  assert.equal(nodes(edited).choose.cases.text.args.arg_title, '$draft.title');
  const again = wire(edited, 'choose', 'docx', '$in.topic', 'render', 'argument', 'title');
  assert.equal(nodes(again).choose.cases.docx.args.arg_title, '$in.topic');
  assert.deepEqual(nodes(again).choose.cases.text, nodes(edited).choose.cases.text);
});

test('a new binding crossing a frame creates a typed port when the old scope does not contain the value', () => {
  const retargeted = setTarget(sample, { workflow, node: 'start', branch: null }, 'render');
  const edited = wire(retargeted, 'start', null, '$out.title', 'render', 'argument', 'body');
  const render = nodes(edited).render;
  assert.equal(render.CALL.args.body, '$arg_body');
  assert.equal(render.params.arg_body, 'NonemptyText');
  assert.deepEqual(nodes(edited).start.next.args, { draft: '$out', arg_body: '$out.title' });
  assert.deepEqual(nodes(edited).choose.cases.docx.args, { draft: '$draft', arg_body: '$draft.body' });
});

test('options distinguish model return, pre-call arguments and refine branch-specific event fields', () => {
  assert.ok(!referenceOptions(sample, workflow, 'start').some((o) => o.ref === '$out'));
  assert.ok(referenceOptions(sample, workflow, 'start', { after: true }).some((o) => o.ref === '$out.title'));
  for (const action of ['revise', 'confirm']) {
    const refs = referenceOptions(sample, workflow, 'route', { after: true, branch: action });
    assert.equal(refs.find((o) => o.ref === '$event').type, 'Event<review.' + action + '>');
    assert.equal(
      refs.some((o) => o.ref === '$event.fields.note'),
      action === 'revise',
    );
    assert.ok(refs.some((o) => o.ref === '$event.subject.source.title'));
  }
});

test('Word inputs can reselect the payload of a typed acceptance', () => {
  const definition = structuredClone(sample);
  nodes(definition).render.params = { approved: 'Accepted<TextCandidate>' };
  const cleared = setCallArg(definition, workflow, 'render', 'body', '');
  const options = referenceOptions(cleared, workflow, 'render');
  const payload = options.find(({ ref }) => ref === '$approved.candidate.payload');
  assert.equal(payload.type, 'NonemptyText');
  const restored = setCallArg(cleared, workflow, 'render', 'body', payload.ref);
  assert.equal(nodes(restored).render.CALL.args.body, '$approved.candidate.payload');

  const outputs = referenceOptions(sample, workflow, 'accept', { after: true });
  assert.equal(outputs.find(({ ref }) => ref === '$accepted.candidate.payload').type, 'NonemptyText | Docx');
  assert.equal(outputs.find(({ ref }) => ref === '$accepted.candidate.source.title').type, 'NonemptyText');
});

test('reject stale handles and incompatible handle families without changing the incoming definition', () => {
  const baseline = structuredClone(sample);
  for (const connection of [
    { source: 'choose', sourceHandle: 'case:docx', target: 'render', targetHandle: 'argument:title' },
    {
      source: 'choose',
      sourceHandle: 'value:["docx","$bad"]',
      target: 'render',
      targetHandle: 'parameter:draft',
    },
    { source: 'miss', sourceHandle: 'next', target: 'render', targetHandle: 'enter' },
  ])
    assert.throws(() => connectPorts(sample, workflow, connection));
  assert.deepEqual(sample, baseline);
});

test('insert a Word plugin, retain both old bindings and bypass it reversibly', () => {
  const edited = insertCallOnEdge(sample, workflow, branch, 'word');
  const id = nodes(edited).choose.cases.docx.to;
  assert.deepEqual(nodes(edited)[id], {
    params: { draft: 'Ref<Draft>' },
    CALL: { target: 'word', args: { title: '$draft.title', body: '$draft.body' } },
    next: { to: 'render', args: { draft: '$draft' } },
  });
  assert.ok(canRemoveCallOnEdge(edited, workflow, branch));
  assert.deepEqual(removeCallOnEdge(edited, workflow, branch), sample);
  assert.deepEqual(nodes(edited).choose.cases.text, nodes(sample).choose.cases.text);
  const cards = graphFor(edited, workflow).nodes;
  assert.equal(new Set(cards.map((card) => JSON.stringify(card.position))).size, cards.length);
});

test('place a revision subworkflow on its action branch and use its result downstream', () => {
  const loc = { workflow, node: 'route', branch: 'revise' };
  const edited = insertCallOnEdge(sample, workflow, loc, 'revise@2');
  const id = nodes(edited).route.cases.revise.to;
  assert.deepEqual(nodes(edited)[id].CALL.args, {
    original: '$event.subject.source',
    note: '$event.fields.note',
  });
  const retargeted = setTarget(edited, { workflow, node: id, branch: null }, 'choose');
  const wired = wire(retargeted, id, null, '$out', 'choose', 'parameter', 'draft');
  assert.deepEqual(nodes(wired)[id].next, { to: 'choose', args: { draft: '$out' } });
  assert.equal(canRemoveCallOnEdge(wired, workflow, loc), false);
  assert.throws(() => removeCallOnEdge(wired, workflow, loc), /输出/);
});

test('a join with two inbound paths cannot be silently deleted', () => {
  const shared = setTarget(sample, { ...branch, branch: 'text' }, 'render');
  assert.equal(canRemoveCallOnEdge(shared, workflow, branch), false);
  assert.throws(() => removeCallOnEdge(shared, workflow, branch));
  assert.throws(() => insertCallOnEdge(shared, workflow, branch, 'writer'));
  assert.throws(() => insertCallOnEdge(shared, workflow, branch, workflow));
});

test('a carried port named out survives the added CALL without becoming the new return value', () => {
  const renamed = structuredClone(sample);
  nodes(renamed).render.params = { out: 'Ref<Draft>' };
  nodes(renamed).render.CALL.args = { title: '$out.title', body: '$out.body' };
  nodes(renamed).choose.cases.docx.args = { out: '$draft' };
  const edited = insertCallOnEdge(renamed, workflow, branch, 'word');
  const inserted = nodes(edited)[nodes(edited).choose.cases.docx.to];
  assert.deepEqual(inserted.next.args, { out: '$carry_out' });
  assert.deepEqual(removeCallOnEdge(edited, workflow, branch), renamed);
});

test('a data gesture may not silently retarget a control branch or discard its other bindings', () => {
  assert.throws(
    () => wire(sample, 'choose', 'docx', '$draft', 'wait_text', 'parameter', 'draft'),
    /流程出口/,
  );
  assert.deepEqual(nodes(sample).choose.cases.docx, { to: 'render', args: { draft: '$draft' } });
});

test('a branch-specific argument edit does not alter another consumer of the same local port', () => {
  const join = setTarget(sample, { ...branch, branch: 'text' }, 'render');
  const edited = wire(join, 'choose', 'docx', '$draft.body', 'render', 'argument', 'title');
  const sharedPort = setCallArg(edited, workflow, 'render', 'body', '$arg_title');
  const changed = wire(sharedPort, 'choose', 'docx', '$in.topic', 'render', 'argument', 'title');
  assert.equal(nodes(changed).render.CALL.args.body, '$arg_title');
  assert.equal(nodes(changed).render.CALL.args.title, '$arg_title_2');
  assert.equal(nodes(changed).choose.cases.docx.args.arg_title, '$draft.body');
  assert.equal(nodes(changed).choose.cases.docx.args.arg_title_2, '$in.topic');
  assert.equal(nodes(changed).choose.cases.text.args.arg_title_2, '$draft.title');
});

test('restore the generated entry revision, retain editable port errors and reject broken cached graphs', () => {
  const renamed = structuredClone(sample);
  renamed.workflows['report@4'] = renamed.workflows[workflow];
  delete renamed.workflows[workflow];
  renamed.application.entry = 'report@4';
  renamed.workflows['report@4'].nodes.render.next.args.file = '$draft.body';
  assert.ok(canDrawDraft(renamed, sample));
  for (const saved of [null, {}, { ...renamed, workflows: [] },
    { ...renamed, application: { ...renamed.application, entry: 'toString' } },
    { ...renamed, workflows: { 'report@4': { nodes: { start: {} }, entry: 'start' } } }]) {
    assert.equal(canDrawDraft(saved, sample), false);
  }
});
