// These authoring operations edit the V1 source itself. A rule card groups its
// CALL and exhaustive MATCH, and a revision card groups its human wait and model call.
import { isTextModel } from './graph.mjs';
import { compatiblePlugin, sameValue } from './pluginCatalog.mjs';

export const entryId = '$input';
export const entryFlow = def => def.workflows[def.application.entry];
const next = (to = '', args = {}) => ({ to, args });
const ref = type => 'Ref<' + type + '>';
const deref = type => type?.match(/^Ref<(.+)>$/)?.[1];
const firstField = (def, type) => Object.keys(def.types[type]?.record || {})[0];
const emptyBinding = '';
const safeKey = name => /^[A-Za-z_][A-Za-z0-9_]*$/.test(name) &&
  !Object.hasOwn(Object.prototype, name) && name !== 'prototype';

function check(condition, message) {
  if (!condition) throw new Error(message);
}

export function textRecordTypes(def) {
  return Object.keys(def.types).filter(name => {
    const fields = Object.values(def.types[name]?.record || {});
    return fields.length === 1 && fields[0] === 'NonemptyText';
  });
}

function allow(flow, effects) {
  flow.effects.allow = [...new Set([...flow.effects.allow, ...effects])];
}

function registerType(def, name, shape) {
  if (Object.hasOwn(def.types, name)) {
    check(sameValue(def.types[name], shape), '类型 ' + name + ' 已有其他声明。');
  } else def.types[name] = shape;
}

export function addTextNode(definition, kind, { id, prompt = '', field = 'text', record, alias, plugin }) {
  const def = structuredClone(definition), flow = entryFlow(def), nodes = flow.nodes;
  check(safeKey(id), '节点标识须使用字母、数字和下划线。');
  const ids = kind === 'rule' ? [id, id + '_match'] :
    kind === 'revision' ? [id, id + '_action', id + '_edit'] : [id];
  check(ids.every(key => !Object.hasOwn(nodes, key)), '节点标识已被使用。');

  let model, modelEffects;
  if (kind === 'model' || kind === 'revision') {
    model = alias || Object.keys(def.resources).find(key => isTextModel(def.resources[key]));
    if (plugin) {
      check(plugin.bindings.includes(model) && isTextModel(plugin) && compatiblePlugin(def, model, plugin),
        '请选择已绑定的文本模型。');
      def.resources[model] = { kind: 'plugin', interface: plugin.interface, effects: plugin.effects, usage: plugin.usage };
    }
    check(isTextModel(def.resources[model]), '请先绑定文本模型，再添加模型调用。');
    modelEffects = def.resources[model].effects;
  }
  if (kind === 'model') {
    check(safeKey(field), '请输入有效的输出字段名。');
    check(prompt.trim(), '请填写业务提示词。');
    const type = 'Text_' + field;
    registerType(def, type, { record: { [field]: 'NonemptyText' } });
    def.prompts[id] = prompt;
    nodes[id] = { CALL: { target: model, args: { input: emptyBinding }, prompt: id,
      result: { type, store: 'revision' } }, next: next() };
    allow(flow, ['read.args', ...modelEffects]);
  } else if (kind === 'return') {
    nodes[id] = { params: { value: 'NonemptyText' }, RETURN: '$value' };
  } else {
    const type = record || textRecordTypes(def)[0];
    check(textRecordTypes(def).includes(type), '请先添加具有文本输出的模型节点。');
    const output = firstField(def, type);
    if (kind === 'rule') {
      check(plugin && plugin.bindings.includes(alias) && compatiblePlugin(def, alias, plugin), '请选择已绑定且契约兼容的规则插件。');
      const verdicts = plugin.types[plugin.output]?.enum;
      check(verdicts?.length && Object.values(plugin.inputs).every(t => ['Text','NonemptyText'].includes(t)),
        '规则分支需要文本输入和枚举输出。');
      for (const [name, declaration] of Object.entries(plugin.types)) registerType(def, name, declaration);
      def.resources[alias] = { kind: 'plugin', interface: plugin.interface, inputs: plugin.inputs,
        output: plugin.output, effects: plugin.effects, usage: plugin.usage };
      nodes[id] = { params: { source: ref(type) }, CALL: { target: alias, args: {} },
        next: next(id + '_match', { source: '$source', verdict: '$out' }) };
      nodes[id + '_match'] = { params: { source: ref(type), verdict: plugin.output }, MATCH: '$verdict',
        cases: Object.fromEntries(verdicts.map(value => [value, next()])) };
      allow(flow, plugin.effects);
    } else if (kind === 'revision') {
      check(prompt.trim(), '请填写修订提示词。');
      const subject = 'Candidate_' + type;
      registerType(def, subject, { tag: 'review_' + type, source: ref(type), payload: 'NonemptyText' });
      def.review ||= { actor: 'instance.owner', subjects: [],
        bind: ['instance_id', 'wait_id', 'candidate_id', 'source_revision', 'payload_sha256'],
        actions: { revise: { label: '提交修订', fields: { note: 'NonemptyText' }, via: ['form'] } } };
      def.policies ||= {};
      check(Object.keys(def.review.actions).length === 1 && def.review.actions.revise?.fields?.note === 'NonemptyText',
        '已有审阅契约与此修订节点不兼容。');
      if (!def.review.subjects.includes(subject)) def.review.subjects.push(subject);
      nodes[id] = { params: { source: ref(type) }, AWAIT: { form: 'review',
        subject: { type: subject, source: '$source', payload: '$source.' + output } },
        next: next(id + '_action', { event: '$event' }) };
      nodes[id + '_action'] = { params: { event: 'Event<review>' }, MATCH: '$event.action',
        cases: { revise: next(id + '_edit', { event: '$event' }) } };
      const key = id + '_edit';
      def.prompts[key] = prompt;
      const args = Object.fromEntries(Object.keys(flow.inputs).map(name => [name, '$in.' + name]));
      nodes[key] = { params: { event: 'Event<review.revise>' }, CALL: { target: model, prompt: key,
        args: { ...args, original: '$event.subject.payload', note: '$event.fields.note' },
        result: { type, store: 'revision', derived_from: '$event.subject.source' } }, next: next() };
      allow(flow, ['read.args', 'wait.owner', 'read.review_subject', ...modelEffects]);
    } else throw new Error('未知的节点类型。');
  }
  return def;
}

export function textCards(def) {
  const flow = entryFlow(def), nodes = flow.nodes;
  const hidden = new Set(), cards = [];
  cards.push({ id: entryId, kind: 'input', inputs: [], outputs: Object.keys(flow.inputs) });
  for (const [id, node] of Object.entries(nodes)) {
    let kind, type, exits, inputs, outputs, promptKey, children = [];
    if (node.AWAIT && nodes[node.next?.to]?.MATCH === '$event.action') {
      const route = node.next.to, edit = nodes[route].cases?.revise?.to;
      if (!nodes[edit]?.CALL?.result) continue;
      children = [route, edit];
      kind = 'revision'; type = nodes[edit].CALL.result.type; inputs = ['source'];
      outputs = [firstField(def, type)]; exits = [nodes[edit].next]; promptKey = nodes[edit].CALL.prompt;
    } else if (def.resources[node.CALL?.target]?.kind === 'plugin' && nodes[node.next?.to]?.MATCH === '$verdict') {
      const match = node.next.to;
      children = [match]; kind = 'rule'; type = deref(node.params?.source);
      inputs = Object.keys(def.resources[node.CALL.target].inputs);
      outputs = Object.keys(nodes[match].cases); exits = Object.values(nodes[match].cases);
    } else if (node.CALL?.result) {
      kind = 'model'; type = node.CALL.result.type; inputs = ['input']; outputs = [firstField(def, type)];
      exits = [node.next]; promptKey = node.CALL.prompt;
    } else if (node.RETURN) {
      kind = 'return'; inputs = ['value']; outputs = []; exits = [];
    } else continue;
    children.forEach(child => hidden.add(child));
    cards.push({ id, kind, type, inputs, outputs, exits, children, promptKey, alias: node.CALL?.target });
  }
  return cards.filter(card => !hidden.has(card.id));
}

export function wireTextNodes(definition, from, outlet, to, inlet) {
  const def = structuredClone(definition), flow = entryFlow(def), nodes = flow.nodes;
  const cards = textCards(def), source = cards.find(c => c.id === from), target = cards.find(c => c.id === to);
  check(source?.outputs.includes(outlet) && target?.inputs.includes(inlet), '请选择两端有效的端口。');
  check(from !== to, '请通过独立的后继节点连接。');
  if (from === entryId) {
    check(['model', 'return'].includes(target.kind), '工作流输入可连接模型或直接返回。');
    check(!flow.entry || flow.entry === to, '入口已有连接，请先移除旧连线。');
    flow.entry = to;
    if (target.kind === 'model') {
      delete nodes[to].params;
      nodes[to].CALL.args.input = '$in.' + outlet;
    } else {
      delete nodes[to].params;
      nodes[to].RETURN = '$in.' + outlet;
    }
    allow(flow, ['read.args']);
    return def;
  }
  check(flow.entry !== to, '入口节点不能接收其他节点的运行结果。');
  const edge = source.exits[source.outputs.indexOf(outlet)];
  const sourceRef = source.kind === 'rule' ? '$source' : '$out';
  const field = firstField(def, source.type), value = sourceRef + '.' + field;
  const dest = nodes[to];
  if (target.kind === 'rule' || target.kind === 'revision') {
    check(source.type === target.type, '两端的稿件类型不同，请选择相同的稿件类型。');
    if (target.kind === 'rule') dest.CALL.args[inlet] = '$source.' + field;
    Object.assign(edge, next(to, { source: sourceRef }));
  } else if (target.kind === 'return') {
    dest.params = { value: 'NonemptyText' }; dest.RETURN = '$value';
    Object.assign(edge, next(to, { value }));
  } else if (target.kind === 'model') {
    dest.params = { input: 'NonemptyText' }; dest.CALL.args.input = '$input';
    Object.assign(edge, next(to, { input: value }));
  }
  return def;
}

export function textConnections(def) {
  const flow = entryFlow(def), cards = textCards(def), wires = [];
  const start = flow.nodes[flow.entry];
  const source = (start?.CALL?.args.input || start?.RETURN || '').match(/^\$in\.(\w+)$/);
  if (source) wires.push({ from: entryId, outlet: source[1], to: flow.entry, inlet: start.RETURN ? 'value' : 'input' });
  for (const card of cards) {
    (card.exits || []).forEach((edge, i) => {
      const dest = cards.find(c => c.id === edge?.to);
      if (!dest) return;
      const ports = dest.kind === 'rule' ? dest.inputs.filter(name => flow.nodes[dest.id].CALL.args[name]) : dest.inputs;
      for (const inlet of ports) wires.push({ from: card.id, outlet: card.outputs[i], to: dest.id, inlet });
    });
  }
  return wires;
}

export function removeWire(definition, wire) {
  const def = structuredClone(definition), flow = entryFlow(def), nodes = flow.nodes;
  if (wire.from === entryId) {
    flow.entry = '';
    if (nodes[wire.to]?.CALL) nodes[wire.to].CALL.args.input = emptyBinding;
    else if (nodes[wire.to]?.RETURN) {
      nodes[wire.to].params = { value: 'NonemptyText' };
      nodes[wire.to].RETURN = '$value';
    }
    return def;
  }
  const card = textCards(def).find(item => item.id === wire.from);
  const edge = card?.exits[card.outputs.indexOf(wire.outlet)];
  if (edge) Object.assign(edge, next());
  return def;
}

export function removeTextNode(definition, id) {
  const def = structuredClone(definition), flow = entryFlow(def);
  const card = textCards(def).find(item => item.id === id && item.kind !== 'input');
  check(card, '请选择工作流节点。');
  const removed = new Set([id, ...card.children]);
  if (removed.has(flow.entry)) flow.entry = '';
  for (const node of Object.values(flow.nodes)) {
    for (const edge of [node.next, ...Object.values(node.cases || {})]) {
      if (edge && removed.has(edge.to)) Object.assign(edge, next());
    }
  }
  removed.forEach(key => delete flow.nodes[key]);
  if (card.promptKey && !Object.values(flow.nodes).some(node => node.CALL?.prompt === card.promptKey)) delete def.prompts[card.promptKey];
  return def;
}

// A saved document can use the entire V1 language. Only show the compact editor
// when its cards and ports account for every instruction and every edge binding.
export function fitsTextCanvas(def) {
  const flow = entryFlow(def);
  if (Object.values(flow.nodes).some(node => node.AWAIT?.interaction || node.AWAIT?.channel)) return false;
  if (Object.keys(def.workflows).length !== 1 || flow.output !== 'NonemptyText' ||
      Object.values(flow.inputs).some(type => !['NonemptyText', 'Text'].includes(type))) return false;
  const cards = textCards(def).filter(c => c.kind !== 'input');
  const covered = cards.flatMap(c => [c.id, ...c.children]);
  if (covered.length !== Object.keys(flow.nodes).length || new Set(covered).size !== covered.length) return false;
  const byId = new Map(cards.map(c => [c.id, c]));
  const textTypes = new Set(textRecordTypes(def));
  for (const card of cards) {
    const node = flow.nodes[card.id], input = card.id === flow.entry;
    if (card.kind !== 'return' && !textTypes.has(card.type)) return false;
    if (card.kind === 'model') {
      if (Object.keys(node.CALL.args).length !== 1 || !Object.hasOwn(node.CALL.args, 'input') ||
          node.CALL.result.derived_from || (node.CALL.args.input && !(input
            ? Object.keys(flow.inputs).some(name => node.CALL.args.input === '$in.' + name)
            : node.CALL.args.input === '$input'))) return false;
    } else if (card.kind === 'return') {
      if (!(input ? Object.keys(flow.inputs).some(name => node.RETURN === '$in.' + name) : node.RETURN === '$value')) return false;
    } else if (card.kind === 'rule') {
      const result = firstField(def, card.type);
      if (!sameValue(node.next.args, { source: '$source', verdict: '$out' }) ||
          Object.values(node.CALL.args).some(ref => ref !== '$source.' + result)) return false;
    } else if (card.kind === 'revision') {
      const [route, edit] = card.children, branches = flow.nodes[route].cases;
      const revision = flow.nodes[edit].CALL;
      if (Object.keys(branches).length !== 1 || !sameValue(branches.revise.args, { event: '$event' }) ||
          !sameValue(node.next.args, { event: '$event' }) || node.AWAIT.subject.source !== '$source' ||
          node.AWAIT.subject.payload !== '$source.' + firstField(def, card.type) ||
          !sameValue(revision.args, {
            ...Object.fromEntries(Object.keys(flow.inputs).map(k => [k, '$in.' + k])),
            original: '$event.subject.payload', note: '$event.fields.note',
          }) || revision.result.derived_from !== '$event.subject.source') return false;
    }
    for (const edge of card.exits) {
      if (!edge.to) continue; // A disconnected port is an editable text draft.
      const dest = byId.get(edge.to), source = card.kind === 'rule' ? '$source' : '$out';
      if (!dest) return false;
      const value = source + '.' + firstField(def, card.type);
      const args = dest.kind === 'return' ? { value } : dest.kind === 'model' ? { input: value } : { source };
      if (!sameValue(edge.args, args)) return false;
    }
  }
  return !flow.entry || ['model', 'return'].includes(byId.get(flow.entry)?.kind);
}
