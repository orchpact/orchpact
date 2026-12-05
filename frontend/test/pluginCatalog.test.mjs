import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import {
  workspaceResources,
  missingBindings,
  insertWorkspaceCall,
  suggestedAlias,
} from '../src/pluginCatalog.mjs';

const definition = JSON.parse(
  readFileSync(new URL('../../tests/fixtures/workflows/report-assistant/workflow.json', import.meta.url)),
);
const wf = definition.application.entry;
const loc = { workflow: wf, node: 'choose', branch: 'docx' };
const spec = definition.resources.word;
const word = {
  id: 'word-export',
  name: 'Word 导出',
  version: '1.0.0',
  interface: spec.interface,
  inputs: spec.inputs,
  output: spec.output,
  types: { Docx: definition.types.Docx },
  usage: spec.usage,
  effects: spec.effects,
};
const catalog = (plugins = [], resources = {}) => ({ workspace_id: 'report-demo', plugins, resources });
const required = (plugins, format) =>
  missingBindings(definition, null, { format }, workspaceResources(definition, plugins));

test('text stays available and Word is blocked when the host has no Word plugin', () => {
  const state = catalog();
  const resources = workspaceResources(definition, state);
  assert.equal(resources.get('word').status, 'unbound');
  assert.deepEqual(required(state, 'text'), []);
  assert.deepEqual(required(state, 'docx'), ['word']);
  assert.throws(() => insertWorkspaceCall(definition, wf, loc, 'word', resources), /缺少/);
});

test('globally installed plugin only enters the palette after the workspace binds a matching version', () => {
  const unbound = catalog([{ ...word, bindings: [] }], { word: { status: 'unbound' } });
  assert.deepEqual(required(unbound, 'docx'), ['word']);
  assert.equal(suggestedAlias(definition, unbound, word), 'word');
  const bound = catalog([{ ...word, bindings: ['word'] }], { word: { status: 'bound' } });
  assert.deepEqual(required(bound, 'docx'), []);
  const result = insertWorkspaceCall(definition, wf, loc, 'word', workspaceResources(definition, bound));
  assert.equal(result.workflows[wf].nodes.call_word.CALL.target, 'word');
  assert.deepEqual(result.resources, definition.resources);
  assert.deepEqual(required(catalog([], { word: { status: 'unavailable' } }), 'docx'), ['word']);
});

test('a new bound third-party interface contributes only its own declaration and types', () => {
  const outputType = { file_media: 'application/vnd.oasis.opendocument.text' };
  const other = {
    ...word,
    id: 'office-export',
    name: '开放文档',
    interface: 'document.odt.render@1',
    output: 'Odt',
    types: { Odt: outputType },
    effects: ['plugin.office', 'artifact.create'],
    bindings: ['odt'],
  };
  const base = catalog([other]);
  const resources = workspaceResources(definition, base);
  assert.equal(resources.get('odt').status, 'bound');
  const result = insertWorkspaceCall(definition, wf, loc, 'odt', resources);
  assert.deepEqual(result.types.Odt, outputType);
  assert.equal(result.resources.odt.interface, other.interface);
  assert.deepEqual(result.resources.odt.effects, other.effects);
  assert.deepEqual(result.workflows[wf].nodes.call_odt.CALL.args, {
    title: '$draft.title',
    body: '$draft.body',
  });
  assert.deepEqual(result.workflows[wf].effects, definition.workflows[wf].effects);
  assert.equal(definition.types.Odt, undefined);
  assert.equal(definition.resources.odt, undefined);
});

test('binding an already authorized capability under a new alias preserves its declared effects', () => {
  const state = catalog([{ ...word, bindings: ['reporter'] }]);
  const result = insertWorkspaceCall(definition, wf, loc, 'reporter', workspaceResources(definition, state));
  assert.equal(result.workflows[wf].nodes.call_reporter.CALL.target, 'reporter');
  assert.deepEqual(result.resources.reporter.effects, spec.effects);
  assert.deepEqual(result.workflows[wf].effects, definition.workflows[wf].effects);
  assert.ok(!result.resources.reporter.effects.includes('plugin.reporter'));
});

test('conflicting nominal types and incompatible contracts cannot be inserted', () => {
  for (const invalid of [
    { ...word, inputs: { ...word.inputs, title: 'Text' } },
    { ...word, output: 'Text' },
    { ...word, effects: ['plugin.word', 'network.write'] },
    { ...word, types: { Docx: { file_media: 'text/plain' } } },
  ]) {
    const resources = workspaceResources(definition, catalog([{ ...invalid, bindings: ['word'] }]));
    assert.equal(resources.get('word').status, 'incompatible');
    assert.throws(() => insertWorkspaceCall(definition, wf, loc, 'word', resources), /缺少/);
  }
});

test('modified paths preflight the compiler-proven partition rather than only the format field', () => {
  const modified = structuredClone(definition);
  modified.resources.archive = { ...spec };
  const compiled = {
    requirements: [
      { inputs: { format: 'text' }, required_resources: ['archive', 'writer'] },
      { inputs: { format: 'docx' }, required_resources: ['word', 'writer'] },
    ],
  };
  assert.deepEqual(
    missingBindings(modified, compiled, { format: 'text' }, workspaceResources(modified, catalog())),
    ['archive'],
  );
});

test('inserting a bound model declares its prompt and per-call revision type', () => {
  const model = { id: 'text-model', name: '文本模型', interface: 'model.text.generate@1', inputs: {}, output: 'Text',
    types: {}, effects: ['plugin.model'], usage: 'request', bindings: ['second_writer'] };
  const catalog = { resources: { second_writer: { status: 'bound' } }, plugins: [model] };
  const def = definition;
  const flow = def.application.entry;
  const edited = insertWorkspaceCall(def, flow, { workflow: flow, node: 'choose', branch: 'text' }, 'second_writer',
    workspaceResources(def, catalog));
  const call = edited.workflows[flow].nodes.call_second_writer.CALL;
  assert.equal(edited.prompts[call.prompt], '');
  assert.equal(call.result.store, 'revision');
  assert.deepEqual(edited.types[call.result.type], { record: { text: 'NonemptyText' } });
  assert.equal(Object.hasOwn(edited.resources.second_writer, 'inputs'), false);
});
