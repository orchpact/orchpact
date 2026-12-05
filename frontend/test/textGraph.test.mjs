import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { addTextNode, entryFlow, entryId, fitsTextCanvas, removeTextNode, removeWire, textCards, textConnections, wireTextNodes } from '../src/textGraph.mjs';

function blank() {
  return { application: { id: 'fixture', entry: 'main@1' }, prompts: {}, types: {}, resources: {
    writer: { kind: 'core.text', effects: ['model.writer'], usage: 'tokens' } },
    workflows: { 'main@1': { inputs: { source: 'NonemptyText' }, output: 'NonemptyText', entry: '', nodes: {},
      effects: { allow: [] } } } };
}
const rule = { name: '校验段落', interface: 'text.paragraphs@2', inputs: { body: 'Text' },
  output: 'Shape', types: { Shape: { enum: ['ready', 'amend'] } },
  effects: ['plugin.paragraphs'], usage: 'check', bindings: ['shape'] };

test('portable copies retain all their visible ports or use the full instruction canvas', () => {
  const load = name => JSON.parse(readFileSync(new URL('../../tests/fixtures/workflows/' + name + '/workflow.json', import.meta.url)));
  const meeting = load('meeting-actions');
  meeting.application.id = 'workflow-copy';
  assert.equal(fitsTextCanvas(meeting), true);
  assert.equal(textConnections(meeting).length, 5);
  const report = load('report-assistant');
  report.application.id = 'another-copy';
  assert.equal(fitsTextCanvas(report), false);
  entryFlow(meeting).nodes.check_match.cases.complete.args.value = '$in.transcript';
  assert.equal(fitsTextCanvas(meeting), false);
  assert.equal(fitsTextCanvas(blank()), true);
});

test('named ports, enum cases, human correction and recheck survive a stored JSON round trip', () => {
  let d = addTextNode(blank(), 'model', { id:'write', field:'section', prompt:'分段整理。' });
  d = addTextNode(d, 'rule', { id:'gate', alias:'shape', plugin:rule });
  d = addTextNode(d, 'return', { id:'end' });
  d = addTextNode(d, 'revision', { id:'amend', prompt:'根据意见分段。' });
  const wires = [
    [entryId, 'source', 'write', 'input'], ['write', 'section', 'gate', 'body'],
    ['gate', 'ready', 'end', 'value'], ['gate', 'amend', 'amend', 'source'], ['amend', 'section', 'gate', 'body'],
  ];
  for (const wire of wires) d = wireTextNodes(d, ...wire);
  const saved = JSON.parse(JSON.stringify(d)), flow = entryFlow(saved);
  assert.deepEqual(textConnections(saved).map(w => [w.from,w.outlet,w.to,w.inlet]), wires);
  assert.equal(flow.entry, 'write');
  assert.deepEqual(flow.nodes.gate.CALL.args, { body:'$source.section' });
  assert.equal(flow.nodes.gate_match.cases.ready.args.value, '$source.section');
  assert.equal(flow.nodes.amend_edit.CALL.result.derived_from, '$event.subject.source');
  assert.equal(flow.nodes.amend_edit.CALL.args.note, '$event.fields.note');
  assert.deepEqual(textCards(saved).map(c => c.kind), ['input','model','rule','return','revision']);
  const rewired = removeWire(saved, textConnections(saved)[1]);
  assert.equal(textConnections(rewired).length, 4);
  assert.equal(textConnections(saved).length, 5);
  assert.throws(() => wireTextNodes(saved, 'gate', 'unknown', 'end', 'value'));
  const removed = removeTextNode(saved, 'amend');
  assert.ok(!entryFlow(removed).nodes.amend_edit);
  assert.equal(entryFlow(removed).nodes.gate_match.cases.amend.to, '');
});

test('an input can return directly without any candidate, review, or model steps', () => {
  const d = wireTextNodes(addTextNode(blank(), 'return', { id:'output' }), entryId, 'source', 'output', 'value');
  assert.deepEqual(entryFlow(d).nodes, { output:{ RETURN:'$in.source' } });
  assert.ok(!d.review);
  assert.deepEqual(removeWire(d, textConnections(d)[0]).workflows['main@1'].nodes.output,
    { params: { value:'NonemptyText' }, RETURN:'$value' });
});
