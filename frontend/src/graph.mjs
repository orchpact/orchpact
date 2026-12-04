// The source workflow owns every edge. Its identity survives retargeting or editing a binding.
const operations = ['CALL', 'MATCH', 'AWAIT', 'ACCEPT', 'RETURN'];

export function edgeId({ workflow, node, branch }) {
  return [workflow, node, branch == null ? 'next' : 'case:' + branch].join('/');
}

function exits(node) {
  if (node.cases) return Object.entries(node.cases);
  return node.next ? [[null, node.next]] : [];
}

function findEdge(definition, { workflow, node, branch }) {
  const source = definition.workflows[workflow].nodes[node];
  const edge = branch == null ? source.next : source.cases?.[branch];
  if (!edge) throw new Error('请选择来源节点已有的流程出口。');
  return edge;
}

function controlHandle(branch) {
  return branch == null ? 'next' : 'case:' + branch;
}

function outputHandle(branch, ref) {
  // React Flow interpolates handle IDs in quoted CSS attribute selectors.
  return 'value:' + encodeURIComponent(JSON.stringify([branch, ref]));
}

function typeName(declaration) {
  return typeof declaration === 'string' ? declaration : declaration?.enum?.join(' | ') || 'Text';
}

function choices(types) {
  return [...new Set(types.flatMap((t) => t.split(' | ')))].join(' | ');
}

function callInputs(def, spec) {
  const callee = Object.hasOwn(def.workflows, spec.target)
    ? def.workflows[spec.target]
    : def.resources[spec.target];
  if (callee?.inputs) return callee.inputs;
  // A text model accepts the named arguments of this particular prompt.
  return Object.fromEntries(Object.keys(spec.args).map((name) => [name, 'Text']));
}

function callOutput(def, spec) {
  const output = def.workflows[spec.target]?.output || def.resources[spec.target]?.output;
  if (output) return typeof output === 'string' ? output : choices(Object.values(output.cases));
  return spec.result ? 'Ref<' + spec.result.type + '>' : undefined;
}

function fieldsFor(def, type) {
  const alternatives = type.split(/\s*\|\s*/);
  if (alternatives.length > 1) {
    const fields = alternatives.map((option) => fieldsFor(def, option));
    return Object.fromEntries(Object.keys(fields[0])
      .filter((key) => fields.every((f) => Object.hasOwn(f, key)))
      .map((key) => [key, choices(fields.map((f) => f[key]))]));
  }
  const accepted = /^Accepted<([^<>]+)>$/.exec(type);
  if (accepted) return { candidate: accepted[1] };
  const ref = /^Ref<(.+)>$/.exec(type);
  const declaration = def.types[ref ? ref[1] : type];
  if (declaration?.record) return declaration.record;
  if (declaration?.tag) return { source: declaration.source, payload: declaration.payload };
  return {};
}

// Offer expressions the compiler can resolve in this instruction's scope. This is
// an authoring aid; validation of types, refinements and provenance stays on the server.
export function referenceOptions(def, workflow, id, { after = false, branch = null } = {}) {
  const flow = def.workflows[workflow],
    node = flow.nodes[id];
  const refs = new Map();
  function add(ref, type, parents = new Set()) {
    if (!type) return;
    refs.set(ref, type);
    if (parents.has(type)) return;
    const seen = new Set([...parents, type]);
    for (const [field, child] of Object.entries(fieldsFor(def, type))) add(ref + '.' + field, child, seen);
    const event = /^Event<review(?:\.([^>]+))?>$/.exec(type);
    if (event) {
      const action = event[1] || (node.MATCH === ref + '.action' && branch);
      if (action && def.review.actions[action]) {
        refs.set(ref, 'Event<review.' + action + '>');
        for (const [field, child] of Object.entries(def.review.actions[action].fields)) {
          add(ref + '.fields.' + field, child, seen);
        }
      }
      const subjects =
        node.AWAIT && after && ref === '$event' ? [node.AWAIT.subject.type] : def.review.subjects;
      const sourceTypes = subjects.map((s) => def.types[s].source);
      add(ref + '.subject', choices(subjects), seen);
      add(ref + '.subject.source', choices(sourceTypes), seen);
      add(ref + '.subject.payload', choices(subjects.map((s) => def.types[s].payload)), seen);
    }
  }

  for (const [name, type] of Object.entries(node.params || {})) add('$' + name, typeName(type));
  if (after && node.CALL) add('$out', callOutput(def, node.CALL));
  if (after && node.AWAIT) add('$event', 'Event<review>');
  if (after && node.ACCEPT) add('$accepted', choices(def.review.subjects.map((s) => 'Accepted<' + s + '>')));
  for (const [name, type] of Object.entries(flow.inputs)) add('$in.' + name, typeName(type));
  return [...refs].map(([ref, type]) => ({ ref, type }));
}

function setBranch(def, loc, target) {
  const nodes = def.workflows[loc.workflow].nodes;
  if (!Object.hasOwn(nodes, target)) throw new Error('目标节点不存在。');
  const edge = findEdge(def, loc);
  if (edge.to === target) return edge;
  const available = new Map(
    referenceOptions(def, loc.workflow, loc.node, { after: true, branch: loc.branch }).map(
      ({ ref, type }) => [ref, type],
    ),
  );
  const args = {};
  for (const [port, type] of Object.entries(nodes[target].params || {})) {
    // Keep existing user choices. Only infer a new binding when its port name or
    // the instruction's single result identifies a suitable value.
    if (Object.hasOwn(edge.args, port)) args[port] = edge.args[port];
    else {
      const match = ['$' + port, '$out', '$event', '$accepted'].find((ref) => available.get(ref) === type);
      if (match) args[port] = match;
    }
  }
  edge.to = target;
  edge.args = args;
  return edge;
}

export function setTarget(def, locator, target) {
  const edited = structuredClone(def);
  setBranch(edited, locator, target);
  return edited;
}

export function setEdgeArg(def, locator, port, expr) {
  const edited = structuredClone(def);
  const edge = findEdge(edited, locator);
  const params = edited.workflows[locator.workflow].nodes[edge.to].params || {};
  if (!Object.hasOwn(params, port)) throw new Error('目标节点没有这个输入端口。');
  if (expr) edge.args[port] = expr;
  else delete edge.args[port];
  return edited;
}

export function setCallArg(def, workflow, id, port, expr) {
  const edited = structuredClone(def),
    spec = edited.workflows[workflow].nodes[id].CALL;
  if (!spec || !Object.hasOwn(callInputs(edited, spec), port)) throw new Error('调用没有这个输入端口。');
  if (!expr) delete spec.args[port];
  else spec.args[port] = expr;
  return edited;
}

function previousExpression(local, incoming) {
  if (local?.startsWith('$in.')) return local;
  if (!local) return undefined;
  const [key, ...path] = local.slice(1).split('.');
  const value = incoming.args[key];
  return value && [value, ...path].join('.');
}

function usesPort(value, ref) {
  if (typeof value === 'string') return value === ref || value.startsWith(ref + '.');
  return value !== null && typeof value === 'object' && Object.values(value).some((v) => usesPort(v, ref));
}

function bindCallArgument(def, loc, edge, port, ref) {
  const nodes = def.workflows[loc.workflow].nodes,
    target = nodes[edge.to];
  const spec = target.CALL;
  if (!spec || !Object.hasOwn(callInputs(def, spec), port)) throw new Error('调用没有这个输入端口。');
  const allIncoming = Object.values(nodes)
    .flatMap((n) => exits(n).map(([, e]) => e))
    .filter((e) => e.to === edge.to);
  const old = spec.args[port];
  if (previousExpression(old, edge) === ref) return;

  // Prefer expressing a value in terms of the already declared destination inputs.
  const matched = Object.entries(edge.args)
    .sort((a, b) => b[1].length - a[1].length)
    .find(([, value]) => ref === value || ref.startsWith(value + '.'));
  if (allIncoming.length === 1 && (ref.startsWith('$in.') || matched)) {
    spec.args[port] = ref.startsWith('$in.') ? ref : '$' + matched[0] + ref.slice(matched[1].length);
    return;
  }
  // A join can bind the same argument differently on each incoming edge. Carry
  // it through a dedicated named port; retain the old value on every other path.
  target.params ||= {};
  const stem = 'arg_' + port;
  let name = stem,
    suffix = 2;
  while (Object.hasOwn(target.params, name)) {
    const local = '$' + name;
    const otherArgs = Object.entries(spec.args)
      .filter(([key]) => key !== port)
      .map(([, value]) => value);
    if (old === local && !usesPort(otherArgs, local) && !usesPort(target.next, local)) {
      edge.args[name] = ref;
      return;
    }
    name = stem + '_' + suffix++;
  }
  for (const incoming of allIncoming) {
    const value = incoming === edge ? ref : previousExpression(old, incoming);
    if (value) incoming.args[name] = value;
  }
  target.params[name] = typeName(callInputs(def, spec)[port]);
  spec.args[port] = '$' + name;
}

function freshName(stem, occupied) {
  let name = stem,
    index = 2;
  while (Object.hasOwn(occupied, name)) name = stem + '_' + index++;
  return name;
}

// Editing a model node owns its text. Split a shared reference before writing the new draft.
export function setCallPrompt(def, workflow, id, text) {
  const call = def.workflows[workflow]?.nodes[id]?.CALL;
  if (!call || def.resources[call.target]?.kind !== 'core.text')
    throw new Error('请选择文本模型节点。');
  const prompts = def.prompts || {};
  let name = call.prompt;
  if (typeof name === 'string' && Object.hasOwn(prompts, name) && prompts[name] === text) return def;

  const references = Object.values(def.workflows).flatMap((flow) =>
    Object.values(flow.nodes).map((node) => node.CALL?.prompt).filter((key) => typeof key === 'string'),
  );
  if (typeof name !== 'string' || !/^[A-Za-z_][A-Za-z0-9_]*$/.test(name)
      || references.filter((key) => key === name).length > 1) {
    // Reserve dangling references too, so editing this node cannot repair or alter another.
    const occupied = Object.fromEntries(references.map((key) => [key, true]));
    name = freshName('prompt_' + id.replace(/[^A-Za-z0-9_]/g, '_'), { ...prompts, ...occupied });
  }
  const edited = structuredClone(def);
  edited.prompts = { ...prompts, [name]: text };
  edited.workflows[workflow].nodes[id].CALL.prompt = name;
  return edited;
}

function autoArgument(refs, name, declaration, requirement) {
  if (requirement?.args[name]) {
    const event = refs.find((r) => r.type === 'Event<' + requirement.form + '.' + requirement.action + '>');
    return event && refs.find((r) => r.ref === event.ref + '.' + requirement.args[name])?.ref;
  }
  const expected = typeName(declaration);
  const named = refs.filter(
    (r) =>
      (r.type === expected || (r.type === 'NonemptyText' && expected === 'Text')) &&
      (r.ref === '$' + name || r.ref.endsWith('.' + name)),
  );
  return named.find((r) => r.ref === '$' + name)?.ref || (named.length === 1 ? named[0].ref : undefined);
}

// Insert a real CALL in the chosen transfer. The old target receives the very same
// values through the new node's local ports until the author explicitly wires $out.
export function insertCallOnEdge(def, workflow, locator, target) {
  if (locator.workflow !== workflow) throw new Error('请选择当前工作流中的连线。');
  const child = def.workflows[target],
    resource = def.resources[target];
  if (target === workflow || (!child && resource?.kind !== 'plugin')) {
    throw new Error('请选择另一个子流程或已声明的插件。');
  }
  const edited = structuredClone(def);
  const nodes = edited.workflows[workflow].nodes,
    incoming = findEdge(edited, locator);
  const previous = nodes[incoming.to],
    params = {},
    args = {},
    forwarded = {};
  for (const [port, type] of Object.entries(previous.params || {})) {
    // $out on a CALL successor always denotes the newly produced value.
    const local = port === 'out' ? freshName('carry_out', previous.params) : port;
    params[local] = type;
    if (Object.hasOwn(incoming.args, port)) args[local] = incoming.args[port];
    forwarded[port] = '$' + local;
  }
  const id = freshName('call_' + target.replace(/[^A-Za-z0-9_]/g, '_'), nodes);
  const spec = { target, args: {} };
  nodes[id] = { params, CALL: spec, next: { to: incoming.to, args: forwarded } };
  incoming.to = id;
  incoming.args = args;
  const refs = referenceOptions(edited, workflow, id);
  for (const [port, kind] of Object.entries(callInputs(edited, spec))) {
    const ref = autoArgument(refs, port, kind, child?.requires_event);
    if (ref) spec.args[port] = ref;
  }
  return edited;
}

function bypassPlan(def, workflow, locator) {
  if (locator.workflow !== workflow) throw new Error('请选择当前工作流中的连线。');
  const flow = def.workflows[workflow],
    incoming = findEdge(def, locator);
  const id = incoming.to,
    node = flow.nodes[id];
  const allIncoming = Object.values(flow.nodes)
    .flatMap((n) => exits(n).map(([, e]) => e))
    .filter((e) => e.to === id);
  if (!node?.CALL || flow.entry === id || allIncoming.length !== 1 || node.next.to === id) {
    throw new Error('仅可移除有单一入口的非入口调用节点。');
  }
  const args = {};
  for (const [port, local] of Object.entries(node.next.args)) {
    const ref = previousExpression(local, incoming);
    if (local === '$out' || local.startsWith('$out.') || !ref) {
      throw new Error('后继仍使用该调用的输出，请先改接可保留的来源。');
    }
    args[port] = ref;
  }
  return { id, to: node.next.to, args };
}

export function canRemoveCallOnEdge(def, workflow, locator) {
  try {
    bypassPlan(def, workflow, locator);
    return true;
  } catch {
    return false;
  }
}

export function removeCallOnEdge(def, workflow, locator) {
  const { id, to, args } = bypassPlan(def, workflow, locator);
  const edited = structuredClone(def);
  Object.assign(findEdge(edited, locator), { to, args });
  delete edited.workflows[workflow].nodes[id];
  return edited;
}

// Convert a React Flow drag into a source edit. No UI-only connections are created.
export function connectPorts(def, workflow, { source, sourceHandle, target, targetHandle }) {
  const nodes = def.workflows[workflow].nodes;
  if (!Object.hasOwn(nodes, source) || !Object.hasOwn(nodes, target))
    throw new Error('连线必须位于同一工作流。');
  const sourceNode = nodes[source];
  const control = exits(sourceNode).find(([branch]) => controlHandle(branch) === sourceHandle);
  if (control && targetHandle === 'enter') {
    return setTarget(def, { workflow, node: source, branch: control[0] }, target);
  }
  if (!sourceHandle?.startsWith('value:') || !/^(parameter|argument):/.test(targetHandle || '')) {
    throw new Error('流程出口连接流程入口，数据输出连接具名输入端口。');
  }
  const [branch, ref] = JSON.parse(decodeURIComponent(sourceHandle.slice('value:'.length)));
  const available = referenceOptions(def, workflow, source, { after: true, branch });
  if (!available.some((option) => option.ref === ref)) throw new Error('来源节点不提供这个值。');
  const [role, port] = targetHandle.split(':');
  const edited = structuredClone(def),
    loc = { workflow, node: source, branch };
  const edge = findEdge(edited, loc);
  if (edge.to !== target) throw new Error('请先把流程出口接到目标节点，再绑定该步骤的数据端口。');
  if (role === 'argument') bindCallArgument(edited, loc, edge, port, ref);
  else {
    if (!Object.hasOwn(nodes[target].params || {}, port)) throw new Error('目标节点没有这个输入端口。');
    edge.args[port] = ref;
  }
  return edited;
}

// Presentation metadata for the sample. It never enters the source or execution artifact.
const reportView = {
  start: ['撰写初稿', 0, 0],
  choose: ['选择交付格式', 232, 0],
  wait_text: ['预览文本', 464, 0],
  render: ['Word 渲染', 232, 168],
  wait_word: ['预览 Word', 464, 168],
  route: ['处理审核动作', 696, 80],
  rewrite: ['修订稿件', 696, 345],
  accept: ['确认定稿', 464, 345],
  done: ['交付报告', 232, 345],
};
const operationTitles = { MATCH: '条件分支', AWAIT: '等待审核', ACCEPT: '确认候选', RETURN: '返回结果' };

function positionsFor(def, workflow) {
  const flow = def.workflows[workflow],
    nodes = flow.nodes;
  const positions = new Map();
  const sample = def.application.id === 'report-assistant' && workflow === def.application.entry;
  if (sample) {
    for (const [id, [, x, y]] of Object.entries(reportView)) {
      if (Object.hasOwn(nodes, id)) positions.set(id, { x, y });
    }
  }
  const pending = [flow.entry, ...Object.keys(nodes)],
    order = new Set();
  // Follow successors before laying out remaining (including currently disconnected) nodes.
  function visit(id) {
    if (order.has(id) || !Object.hasOwn(nodes, id)) return;
    order.add(id);
    for (const [, edge] of exits(nodes[id])) visit(edge.to);
  }
  for (const id of pending) visit(id);
  for (const id of order) {
    if (positions.has(id)) continue;
    if (!sample) {
      const i = positions.size;
      positions.set(id, { x: (i % 4) * 232, y: Math.floor(i / 4) * 168 });
      continue;
    }
    const parent = Object.entries(nodes).find(([, n]) => exits(n).some(([, e]) => e.to === id))?.[0];
    const before = positions.get(parent),
      after = positions.get(nodes[id].next?.to);
    const preferred =
      before && after
        ? { x: (before.x + after.x) / 2, y: (before.y + after.y) / 2 }
        : before || after || { x: 0, y: 0 };
    const occupied = [...positions.values()];
    let best,
      distance = Infinity;
    // Reserve enough space for a compact card; insertion never stacks a node on top of another.
    for (let y = 0; y <= Math.max(...occupied.map((p) => p.y), 0) + 180; y += 168) {
      for (let x = 0; x <= Math.max(...occupied.map((p) => p.x), 0) + 232; x += 232) {
        if (occupied.some((p) => Math.abs(p.x - x) < 200 && Math.abs(p.y - y) < 120)) continue;
        const d = Math.hypot(x - preferred.x, y - preferred.y);
        if (d < distance) {
          best = { x, y };
          distance = d;
        }
      }
    }
    positions.set(id, best);
  }
  return positions;
}

export function graphFor(def, workflow) {
  const flow = def.workflows[workflow],
    edges = [];
  const positions = positionsFor(def, workflow);
  const nodes = Object.entries(flow.nodes).map(([id, node]) => {
    const op = operations.find((key) => Object.hasOwn(node, key));
    const call = node.CALL,
      resource = call && def.resources[call.target];
    const kind = call
      ? resource
        ? resource.kind === 'plugin'
          ? 'plugin'
          : 'model'
        : 'subflow'
      : op.toLowerCase();
    const sample =
      def.application.id === 'report-assistant' && workflow === def.application.entry && reportView[id];
    const title = sample?.[0] || (kind === 'model' ? '文本模型' : call?.target || operationTitles[op]);
    const detail =
      call?.target || node.MATCH || node.AWAIT?.subject.type || node.ACCEPT?.policy || node.RETURN;
    const inputs = Object.entries(node.params || {}).map(([name, type]) => ({
      name,
      type,
      role: 'parameter',
      handle: 'parameter:' + name,
    }));
    if (call)
      for (const [name, type] of Object.entries(callInputs(def, call))) {
        inputs.push({ name, type: typeName(type), role: 'argument', handle: 'argument:' + name });
      }
    const controls = [],
      outputs = [];
    for (const [branch, edge] of exits(node)) {
      const loc = { workflow, node: id, branch };
      const control = controlHandle(branch);
      controls.push({ branch, label: branch ?? '下一步', handle: control });
      const refs = referenceOptions(def, workflow, id, { after: true, branch });
      // Keep actual edge bindings first when choosing a port in a densely wired node.
      const used = new Set(Object.values(edge.args));
      refs.sort((a, b) => Number(used.has(b.ref)) - Number(used.has(a.ref)));
      for (const { ref, type } of refs) {
        outputs.push({ ref, name: ref, type, branch, handle: outputHandle(branch, ref) });
      }
      edges.push({
        id: edgeId(loc),
        source: id,
        target: edge.to,
        sourceHandle: control,
        targetHandle: 'enter',
        label: branch ?? undefined,
        data: { locator: loc, branch, args: { ...edge.args } },
      });
    }
    const position = positions.get(id);
    return {
      id,
      type: 'instruction',
      position,
      data: { id, op, kind, title, detail, interactionLabel: node.AWAIT?.interaction?.label, target: call?.target, controls, inputs, outputs },
    };
  });
  return { nodes, edges };
}

// Check the data this UI actually draws before replacing a working draft or restoring its local copy.
// A semantic error (for example connecting Text to a file input) is still an editable graph.
export function canDrawDraft(source, application) {
  if (source?.format !== application.format || source.application?.id !== application.application.id ||
      typeof source.application?.entry !== 'string' || !source.workflows ||
      !Object.hasOwn(source.workflows, source.application.entry) ||
      !source.resources || !source.types || !source.review) return false;
  try {
    for (const [name, flow] of Object.entries(source.workflows)) {
      if (!flow?.nodes || !Object.hasOwn(flow.nodes, flow.entry)) return false;
      const { nodes, edges } = graphFor(source, name);
      if (!nodes.length || !edges.every(edge => Object.hasOwn(flow.nodes, edge.target))) return false;
      if (nodes.some(node => typeof node.data.detail !== 'string' || typeof node.data.title !== 'string')) return false;
    }
    return true;
  } catch {
    return false;
  }
}
