"""Link a workflow document and verify each frozen-input partition before lowering it."""

from collections import deque
from copy import deepcopy
from dataclasses import dataclass, replace
from hashlib import sha256
from itertools import product
import json

from .schema import CompileError, MODEL_IMAGE_MEDIA, OPS, model_resource, validate


MAX_NODES = 512
MAX_ANALYSIS_UNITS = 20_000
MAX_INPUT_RECORD_DEPTH = 64


def opcode(node):
    return next(op for op in OPS if op in node)


def outgoing(node):
    if 'cases' in node:
        return node['cases'].items()
    return [(None, node['next'])] if 'next' in node else []


def edge_at(workflow, node, branch, target, **details):
    return {'workflow': workflow, 'node': node, 'branch': branch, 'target': target, **details}


def topological(graph, label):
    """Return dependencies first, including for disconnected declarations."""
    result, done = [], set()
    for vertex in sorted(graph):
        if vertex in done:
            continue
        active = {vertex}
        stack = [(vertex, iter(sorted(graph[vertex])))]
        while stack:
            owner, children = stack[-1]
            child = next(children, None)
            if child is None:
                stack.pop()
                done.add(owner)
                active.remove(owner)
                result.append(owner)
            elif child in active:
                path = [key for key, _ in stack] + [child]
                raise CompileError(f'{label}: ' + ' -> '.join(path), cycle=path[path.index(child):])
            elif child not in done:
                active.add(child)
                stack.append((child, iter(sorted(graph[child]))))
    return result


def link(workflows, resources):
    calls = {name: set() for name in workflows}
    for name, flow in workflows.items():
        nodes = flow['nodes']
        for key, node in nodes.items():
            if 'CALL' in node:
                target = node['CALL']['target']
                if target in workflows:
                    calls[name].add(target)
                elif target not in resources:
                    raise CompileError(f'{name}/{key}: unknown CALL target {target}')
            for branch, edge in outgoing(node):
                dest = edge['to']
                locator = edge_at(name, key, branch, dest)
                if dest not in nodes:
                    raise CompileError(f'{name}/{key}: unknown successor {dest}',
                                       workflow=name, node=key, edge=locator)
                ports = nodes[dest].get('params', {})
                if edge['args'].keys() != ports.keys():
                    different = sorted(edge['args'].keys() ^ ports.keys())
                    raise CompileError(f'{name}/{key} -> {dest}: edge argument names differ from ports: {different}',
                                       workflow=name, node=key, edge={**locator, 'port': different[0]})

    try:
        order = topological(calls, 'recursive CALL')
    except CompileError as error:
        owner, callee = error.diagnostic['cycle'][-2:]
        key = next(k for k, n in workflows[owner]['nodes'].items() if n.get('CALL', {}).get('target') == callee)
        error.locate(workflow=owner, node=key, field='CALL.target', reference=callee)
        raise
    always_waits = set()
    for name in order:
        flow = workflows[name]
        immediate = {}
        for key, node in flow['nodes'].items():
            suspends = 'AWAIT' in node or node.get('CALL', {}).get('target') in always_waits
            immediate[key] = set() if suspends else {edge['to'] for _, edge in outgoing(node)}
        # A returning child guards the caller's cycle only if every success path waits.
        can_return = set()
        try:
            node_order = topological(immediate, f'{name}: cycle without AWAIT')
        except CompileError as error:
            cycle = error.diagnostic['cycle']
            path = []
            for source, dest in zip(cycle, cycle[1:]):
                branch = next(b for b, edge in outgoing(flow['nodes'][source]) if edge['to'] == dest)
                path.append(edge_at(name, source, branch, dest))
            error.locate(workflow=name, node=path[-1]['node'], edge=path[-1], path=path)
            raise
        for key in node_order:
            if 'RETURN' in flow['nodes'][key] or immediate[key] & can_return:
                can_return.add(key)
        if flow['entry'] not in can_return:
            always_waits.add(name)
    return order


def call_paths(workflows, entry):
    paths = {entry: ()}
    pending = deque([entry])
    while pending:
        owner = pending.popleft()
        for key, node in workflows[owner]['nodes'].items():
            callee = node.get('CALL', {}).get('target')
            if callee in workflows and callee not in paths:
                paths[callee] = paths[owner] + (f'{owner}/{key}',)
                pending.append(callee)
    return paths


@dataclass(frozen=True, order=True)
class Value:
    kind: str
    # A witness identifies one AWAIT activation, never a candidate's text or its site.
    witness: int = 0
    candidate: str = ''
    action: str = ''
    projection: str = ''
    choices: tuple = ()
    choice: str = ''
    participant: str = ''
    allowed_actions: tuple = ()


def compatible(value, declaration):
    allowed = [part.strip() for part in declaration.split('|')]
    return (value.kind in allowed or
            (value.kind == 'NonemptyText' and 'Text' in allowed) or
            (value.kind.startswith('Event<review.') and 'Event<review>' in allowed))


def expect(value, declaration, where, **location):
    if not compatible(value, declaration):
        raise CompileError(f'{where}: expected {declaration}, got {value.kind}', **location)


def state_key(node, ports, current, inputs):
    # Rename live identities by first use. Two visits with equivalent relationships
    # have the same key, even after arbitrarily many rounds of user revisions.
    identities = {0: 0}

    def rename(witness):
        return identities.setdefault(witness, len(identities))

    for value in inputs.values():
        rename(value.witness)  # Frame inputs survive every jump.
    active = rename(current)
    values = tuple((key, replace(v, witness=rename(v.witness))) for key, v in sorted(ports.items()))
    return node, values, active


def enum_inputs(flow):
    return {key: declaration['enum'] for key, declaration in flow['inputs'].items()
            if isinstance(declaration, dict)}


def check_analysis_size(source):
    """Apply the same preflight to every source before linking or expanding partitions."""
    nodes = units = 0
    for name, flow in source['workflows'].items():
        count = len(flow['nodes'])
        nodes += count
        path = f'workflows.{name}'
        if nodes > MAX_NODES:
            raise CompileError(f'工作流超过 {MAX_NODES} 个节点，请拆分流程。', workflow=name,
                               source_path=path + '.nodes', code='analysis_limit')
        # Stop multiplying as soon as the remaining budget is exceeded.
        cost = max(1, count)
        for choices in enum_inputs(flow).values():
            cost *= len(choices)
            if units + cost > MAX_ANALYSIS_UNITS:
                break
        units += cost
        if units > MAX_ANALYSIS_UNITS:
            raise CompileError(f'工作流的节点与枚举分区组合过多（上限 {MAX_ANALYSIS_UNITS}），请拆分流程。',
                               workflow=name, source_path=path, code='analysis_limit')
    entry = source['application']['entry']
    check_input_records(source['workflows'][entry]['inputs'], source['types'], entry)


def check_input_records(inputs, types, entry):
    """Entry records must admit finite, bounded JSON values."""
    records = {}
    pending = [kind for kind in inputs.values() if isinstance(kind, str)]
    while pending:
        name = pending.pop()
        declaration = types.get(name, {})
        if 'list' in declaration:
            pending.append(declaration['list'])
            continue
        if name in records or 'record' not in declaration:
            continue
        records[name] = declaration['record']
        pending.extend(records[name].values())
    path = f'workflows.{entry}.inputs'
    graph = {name: set(fields.values()) & records.keys() for name, fields in records.items()}
    try:
        order = topological(graph, '入口记录类型包含循环')
    except CompileError as error:
        error.locate(workflow=entry, source_path=path, code='recursive_input_type')
        raise
    sizes, depths = {}, {}
    for name in order:
        sizes[name] = 1 + sum(sizes.get(kind, 1) for kind in records[name].values())
        depths[name] = 1 + max((depths[child] for child in graph[name]), default=0)
        if sizes[name] > MAX_ANALYSIS_UNITS or depths[name] > MAX_INPUT_RECORD_DEPTH:
            raise CompileError(f'入口记录 {name} 的字段过多或嵌套过深，请拆分输入。',
                               workflow=entry, source_path=path, code='analysis_limit')
    if sum(sizes.get(kind, 1) if isinstance(kind, str) else 1 for kind in inputs.values()) > MAX_ANALYSIS_UNITS:
        raise CompileError('入口字段过多，请拆分输入。', workflow=entry, source_path=path, code='analysis_limit')


def frozen_key(values):
    return tuple(sorted(values.items()))


def canonical_json(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'), sort_keys=True, allow_nan=False)


class Step:
    def __init__(self, program, flow, node, inputs, ports, current, summaries):
        self.program = program
        self.flow = flow
        self.node = node
        self.inputs = inputs
        self.ports = ports
        self.current = current
        self.summaries = summaries
        self.used = set()
        self.required = set()
        self.ceiling = set()
        self.actions = program.get('review', {}).get('actions', {})
        self.types = program['types']

    def read(self, ref, extra=None, **location):
        try:
            return self.resolve(ref, extra)
        except CompileError as error:
            error.locate(reference=ref, **location)
            raise

    def resolve(self, ref, extra):
        names = ref.removeprefix('$').split('.')
        if not ref.startswith('$'):
            raise CompileError(f'expected reference, got {ref!r}')
        if names[0] == 'in':
            self.used.add('read.args')
            if len(names) < 2 or names[1] not in self.inputs:
                raise CompileError(f'unknown input {ref}')
            value, path = self.inputs[names[1]], names[2:]
        else:
            scope = self.ports if extra is None else self.ports | extra
            if names[0] not in scope:
                raise CompileError(f'unknown port {ref}')
            value, path = scope[names[0]], names[1:]
        for field in path:
            value = self.field(value, field, ref)
        return value

    def field(self, value, field, ref):
        kind = value.kind
        if kind.startswith('Accepted<') and field == 'candidate':
            self.used.add('read.review_subject')
            return Value(kind[len('Accepted<'):-1])
        if kind.startswith('Event<'):
            if field == 'action':
                return replace(value, kind=':action', choices=value.allowed_actions or tuple(self.actions),
                               choice=value.action)
            if field == 'subject':
                self.used.add('read.review_subject')
                return replace(value, kind=value.candidate, projection='subject')
            if field == 'fields' and value.action:
                return replace(value, kind=':fields', projection='fields')
        if kind == ':fields' and field in self.actions[value.action]['fields']:
            return replace(value, kind=self.actions[value.action]['fields'][field], projection=f'fields.{field}')
        declaration = self.types.get(kind, {})
        if 'tag' in declaration and field == 'tag':
            tags = tuple(self.types[t]['tag'] for t in self.program['review']['subjects'])
            return Value(':enum', choices=tags, choice=declaration['tag'])
        if 'tag' in declaration and field in ('source', 'payload'):
            self.used.add('read.review_subject')
            return replace(value, kind=declaration[field], projection=f'subject.{field}')
        if kind.startswith('Ref<'):
            declaration = self.types[kind[4:-1]]
        if field in declaration.get('record', {}):
            return Value(declaration['record'][field])
        raise CompileError(f'{ref}: {kind} has no accessible field {field}')

    def check_event_args(self, rule, args, refs):
        for name, path in rule['args'].items():
            value = args[name]
            if (not self.current or value.witness != self.current or value.action != rule['action']
                    or value.projection != path):
                raise CompileError(f'{name}: expected current {rule["form"]}.{rule["action"]} event.{path}',
                                   field=f'CALL.args.{name}', reference=refs[name])

    def fresh_witness(self):
        live = [*self.ports.values(), *self.inputs.values()]
        return 1 + max([self.current, *(v.witness for v in live)])

    def call(self, spec):
        target = spec['target']
        args = {k: self.read(ref, field=f'CALL.args.{k}') for k, ref in spec['args'].items()}
        child = self.program['workflows'].get(target)
        if child:
            expected = child['inputs']
        else:
            resource = self.program['resources'][target]
            self.used.update(resource['effects'])
            self.required.add(target)
            if model_resource(resource):
                result = spec['result']
                for name, value in args.items():
                    if resource['kind'] == 'plugin' and name == 'connection':
                        raise CompileError('connection is an installation setting, not a model input',
                                           field='CALL.args.connection', reference=spec['args'][name])
                    declaration = self.types.get(value.kind, {})
                    if declaration.get('file_media') in MODEL_IMAGE_MEDIA:
                        continue
                    if declaration.get('files_media') and set(declaration['files_media']).issubset(MODEL_IMAGE_MEDIA):
                        continue
                    expect(value, 'Text', f'{target}.{name}', field=f'CALL.args.{name}', reference=spec['args'][name])
                base = self.read(result['derived_from']) if 'derived_from' in result else None
                revision_type = f'Ref<{result["type"]}>'
                if base is not None:
                    expect(base, revision_type, 'derived_from')
                revision = self.flow.get('requires_event', {}).get('args', {})
                if 'subject.source' in revision.values() and (
                    not self.current or base is None or base.projection != 'subject.source'
                    or base.witness != self.current
                ):
                    raise CompileError('derived_from must bind the reviewed source revision')
                return [(Value(revision_type), self.current)]
            expected = resource['inputs']
        if args.keys() != expected.keys():
            port = sorted(args.keys() ^ expected.keys())[0]
            raise CompileError(f'{target}: expected arguments {sorted(expected)}, got {sorted(args)}',
                               field=f'CALL.args.{port}', reference=spec['args'].get(port))
        frozen = {}
        for name, declaration in expected.items():
            if isinstance(declaration, dict):
                if args[name].kind != ':enum' or args[name].choice not in declaration['enum']:
                    raise CompileError(f'{target}.{name}: expected a declared enum value',
                                       field=f'CALL.args.{name}', reference=spec['args'][name])
                frozen[name] = args[name].choice
            else:
                expect(args[name], declaration, f'{target}.{name}', field=f'CALL.args.{name}', reference=spec['args'][name])
        if not child:
            kind = resource['output']
            if 'result' in spec and 'subject.source' in self.flow.get('requires_event', {}).get('args', {}).values():
                raise CompileError('a reviewed revision must bind its source as derived_from')
            return [(Value(f'Ref<{kind}>' if 'result' in spec else kind), self.current)]
        if 'requires_event' in child:
            self.check_event_args(child['requires_event'], args, spec['args'])
        summary = self.summaries[target][frozen_key(frozen)]
        self.ceiling.update(summary['effects'])
        self.used.update(summary['used_effects'])
        self.required.update(summary['required_resources'])
        # Rebase identities from the child's private frame onto this call site.
        # A wait visited inside a child invalidates a preceding confirmation.
        outcomes = []
        for template, is_current in sorted(summary['_outcomes']):
            suspends = 'wait.owner' in summary['used_effects'] or 'wait.reviewer' in summary['used_effects']
            active = 0 if suspends else self.current
            witness = 0
            if template.witness == 1:
                witness = self.current
            elif template.witness == 2:
                witness = self.fresh_witness()
            if is_current:
                active = witness
            outcomes.append((replace(template, witness=witness), active))
        return outcomes

    def transitions(self, expected, returns):
        node = self.node
        if 'RETURN' in node:
            value = self.read(node['RETURN'])
            expect(value, expected, 'RETURN', code='return_type', expected=expected, actual=value.kind)
            # 1 denotes the required input event, 2 any locally issued event.
            token = 0
            if value.witness:
                token = 1 if self.flow.get('requires_event') and value.witness == 1 else 2
            returns.add((replace(value, witness=token), bool(value.witness and value.witness == self.current)))
            return []
        if 'MATCH' in node:
            ref = node['MATCH']
            value = self.read(ref)
            choices = self.types.get(value.kind, {}).get('enum', value.choices)
            if not choices:
                raise CompileError(f'MATCH {ref}: expected an enum or event action', field='MATCH', reference=ref)
            if set(node['cases']) != set(choices):
                branch = sorted(node['cases'].keys() ^ set(choices))[0]
                raise CompileError(f'MATCH {ref}: expected exhaustive cases {list(choices)}',
                                   field=f'cases.{branch}', branch=branch)
            branches = []
            for choice in (value.choice,) if value.choice else choices:
                scope = {}
                if value.kind == ':action':
                    # Refinement follows the event witness, including aliases carried on edges.
                    for key, port in self.ports.items():
                        if port.kind.startswith('Event<') and port.witness == value.witness:
                            scope[key] = replace(port, kind=f'Event<review.{choice}>', action=choice)
                branches.append((node['cases'][choice], scope, self.current, choice))
            return branches
        if 'CALL' in node:
            return [(node['next'], {'out': value}, active, None) for value, active in self.call(node['CALL'])]
        if 'AWAIT' in node:
            channel = node['AWAIT'].get('channel')
            if channel:
                self.required.add(channel)
                self.used.update(self.program['resources'][channel]['effects'])
            interaction = node['AWAIT'].get('interaction', {})
            actor = interaction.get('actor', 'owner')
            self.used.add(f'wait.{actor}')
            subject = node['AWAIT']['subject']
            kind = subject['type']
            for key in ('source', 'payload'):
                expect(self.read(subject[key]), self.types[kind][key], f'AWAIT {key}')
            fresh = self.fresh_witness()
            event = Value('Event<review>', witness=fresh, candidate=kind, participant=actor,
                          allowed_actions=tuple(interaction.get('actions', self.actions)))
            return [(node['next'], {'event': event}, fresh, None)]
        spec = node['ACCEPT']
        policy = self.program['policies'][spec['policy']]
        evidence, candidate = self.read(spec['evidence']), self.read(spec['candidate'])
        expect(evidence, f'Event<{policy["event"]}>', 'ACCEPT evidence')
        actor = 'reviewer' if policy['actor'] == 'workspace.reviewer' else 'owner'
        self.used.add(f'accept.{actor}')
        if evidence.participant != actor:
            raise CompileError('ACCEPT policy actor differs from the current human interaction',
                               field='ACCEPT.policy')
        if (not self.current or evidence.witness != self.current or candidate.witness != self.current
                or candidate.projection != 'subject' or candidate.kind != evidence.candidate):
            raise CompileError('ACCEPT requires the exact candidate of the current confirmation event')
        return [(node['next'], {'accepted': Value(f'Accepted<{candidate.kind}>')}, 0, None)]


def analyze_partition(source, name, frozen, summaries, addresses, row_effects):
    flow = source['workflows'][name]
    inputs = {}
    required = set()
    rule = flow.get('requires_event', {})
    current = int(bool(rule))
    for key, declaration in flow['inputs'].items():
        if key in frozen:
            choice = frozen[key]
            inputs[key] = Value(':enum', choices=tuple(declaration['enum']), choice=choice)
            if resource := declaration.get('requires', {}).get(choice):
                required.add(resource)
        else:
            inputs[key] = Value(declaration)
            if key in rule.get('args', {}):
                inputs[key] = Value(declaration, witness=current, action=rule['action'], projection=rule['args'][key])
    effects = set(flow['effects']['allow'])
    for condition, additions in flow['effects'].get('when', {}).items():
        key, value = condition.split('=')
        if frozen[key] == value:
            effects.update(additions)
    expected = flow['output']
    if isinstance(expected, dict):
        expected = expected['cases'][frozen[expected['by_input']]]

    seen, pcs, used, returns = set(), set(), set(), set()
    queue = deque([(flow['entry'], {}, current, ())])
    while queue:
        key, ports, current, trace = queue.popleft()
        identity = state_key(key, ports, current, inputs)
        if identity in seen:
            continue
        seen.add(identity)
        pc = addresses[name, key]
        pcs.add(pc)
        node = flow['nodes'][key]
        step = Step(source, flow, node, inputs, ports, current, summaries)
        try:
            for edge, outputs, active, branch in step.transitions(expected, returns):
                dest = edge['to']
                locator = edge_at(name, key, branch, dest)
                arguments = {}
                for port, declaration in flow['nodes'][dest].get('params', {}).items():
                    ref = edge['args'][port]
                    input_edge = {**locator, 'port': port}
                    value = step.read(ref, outputs, edge=input_edge)
                    expect(value, declaration, f'{key} -> {dest}.{port}', edge=input_edge, reference=ref)
                    arguments[port] = value
                queue.append((dest, arguments, active, (*trace, locator)))
            excess = (step.used | step.ceiling) - effects
            if excess:
                target = node.get('CALL', {}).get('target', opcode(node))
                raise CompileError(f'{key} -> {target}: undeclared effects {sorted(excess)}',
                                   code='effect_limit', effects=sorted(excess))
        except CompileError as error:
            partition = ', '.join(f'{key}={value}' for key, value in sorted(frozen.items()))
            diagnostic = error.diagnostic
            error.locate(workflow=name, node=key)
            if 'branch' in diagnostic:
                branch = diagnostic['branch']
                error.locate(edge=edge_at(name, key, branch, node['cases'].get(branch, {}).get('to')))
            # A return mismatch can surface several merges after the branch which
            # selected the delivery format. Keep both the branch and the full witness.
            selectors = set()
            if diagnostic.get('code') == 'return_type' and isinstance(flow['output'], dict):
                selectors.add(flow['output']['by_input'])
            if diagnostic.get('code') == 'effect_limit':
                for condition, allowed in flow['effects'].get('when', {}).items():
                    if set(diagnostic['effects']).intersection(allowed):
                        selectors.add(condition.partition('=')[0])
            if trace and (selectors or diagnostic.get('code') == 'return_type'):
                match_refs = {f'$in.{selector}' for selector in selectors}
                decision = next((edge for edge in reversed(trace) if
                                 flow['nodes'][edge['node']].get('MATCH') in match_refs), trace[-1])
                error.locate(edge=decision)
            witness = list(trace)
            if diagnostic.get('edge', {}).get('node') == key:
                witness.append(diagnostic['edge'])
            error.locate(path=witness, partition=dict(frozen))
            route = [e['node'] + ('.' + e['branch'] if e['branch'] is not None else '') for e in trace]
            route.append(key)
            raise error.prefixed(f'{name} [{partition}] ' + ' -> '.join(route)) from error
        row_effects[pc].update(step.used)
        used.update(step.used)
        required.update(step.required)
    if not returns:
        raise CompileError(f'{name} {frozen}: no reachable RETURN', workflow=name, node=flow['entry'])
    return {'inputs': frozen, 'output': expected, 'returns': sorted({v.kind for v, _ in returns}), '_outcomes': returns, 'effects': sorted(effects),
            'used_effects': sorted(used), 'required_resources': sorted(required), 'pcs': sorted(pcs)}


def compile_workflow(source, *, libraries=None):
    """Compile a decoded V1 document to a deterministic, JSON-serializable instruction table."""
    if isinstance(source, dict) and ("imports" in source or "plugin" in source):
        from .workflow_libraries import link_application
        source = link_application(source, libraries.get if libraries is not None else None)
    validate(source)
    check_analysis_size(source)
    flows = source['workflows']
    order = link(flows, source['resources'])
    addresses = {}
    entry = source['application']['entry']
    paths = call_paths(flows, entry)
    for name in sorted(flows, key=lambda n: (n != entry, n)):
        for key in sorted(flows[name]['nodes'], key=lambda k: (k != flows[name]['entry'], k)):
            addresses[name, key] = len(addresses)
    summaries = {}
    row_effects = {pc: set() for pc in addresses.values()}
    for name in order:
        flow = flows[name]
        enums = sorted(enum_inputs(flow).items())
        summaries[name] = {}
        reachable = set()
        for values in product(*(domain for _, domain in enums)):
            frozen = dict(zip((key for key, _ in enums), values))
            try:
                part = analyze_partition(source, name, frozen, summaries, addresses, row_effects)
            except CompileError as error:
                if not paths.get(name):
                    raise
                raise error.prefixed(' -> '.join(paths[name])) from error
            summaries[name][frozen_key(frozen)] = part
            reachable.update(part['pcs'])
        for key in flow['nodes']:
            if addresses[name, key] not in reachable:
                raise CompileError(f'{name}/{key}: unreachable node', workflow=name, node=key)

    for parts in summaries.values():
        for part in parts.values():
            del part['_outcomes']

    rows = []
    def lower_edge(owner, edge):
        return {'pc': addresses[owner, edge['to']], 'args': edge['args']}

    for (name, key), pc in addresses.items():
        node = flows[name]['nodes'][key]
        op = opcode(node)
        row = {'pc': pc, 'workflow': name, 'node': key, 'op': op, 'operand': node[op],
               'params': node.get('params', {}), 'effects': sorted(row_effects[pc])}
        if 'next' in node:
            row['next'] = lower_edge(name, node['next'])
        if 'cases' in node:
            row['cases'] = {case: lower_edge(name, edge) for case, edge in node['cases'].items()}
        if op == 'CALL' and node[op]['target'] in flows:
            target = node[op]['target']
            row['callee_pc'] = addresses[target, flows[target]['entry']]
        rows.append(row)
    program = {key: value for key, value in source.items() if key not in ('format', 'workflows', 'presentation')}
    program.update(format='orchpact.ir.v1', entry_pc=addresses[entry, flows[entry]['entry']],
                   instructions=rows, partitions={name: list(parts.values()) for name, parts in summaries.items()},
                   workflows={name: {k: v for k, v in flow.items() if k not in ('nodes', 'entry')} |
                              {'entry_pc': addresses[name, flow['entry']]} for name, flow in flows.items()})
    program['program_sha256'] = sha256(canonical_json(program).encode('utf-8')).hexdigest()
    return deepcopy(program)


def compilation_receipt(program):
    """Describe the exact IR and its per-input binding requirements for the editor."""
    entry = program["application"]["entry"]
    return {
        "program_sha256": program["program_sha256"],
        "instruction_count": len(program["instructions"]),
        "requirements": [{"inputs": part["inputs"], "required_resources": part["required_resources"]}
                         for part in program["partitions"][entry]],
    }
