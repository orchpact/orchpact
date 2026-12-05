import { useEffect, useState } from 'react';
import { ArrowUpRight, Box, ChevronRight, CircleAlert, Code2, GitFork, Plus, Settings2 } from 'lucide-react';
import {
  isTextModel,
  setTarget,
  setEdgeArg,
  setCallArg,
  setCallPrompt,
  referenceOptions,
  removeCallOnEdge,
  canRemoveCallOnEdge,
} from './graph.mjs';
import NodeTrace from './NodeTrace.jsx';
import { diagnosticPlace } from './ParseDialog.jsx';
import { insertWorkspaceCall, statusLabel } from './pluginCatalog.mjs';
import { kindInfo, flowLabel, nodeLabel, locName, edgeName, Act, SelectField } from './shared.jsx';

function InteractionEditor({ def, flow, node, change }) {
  const wait = def.workflows[flow].nodes[node.id].AWAIT;
  const actions = def.review.actions;
  const effects = def.workflows[flow].effects.allow;
  const channels = Object.entries(def.resources).filter(([, resource]) => resource.interface === 'human.task.open@1');
  const waitEffects = [...new Set(['wait.owner', 'wait.reviewer', ...(def.resources[wait.channel]?.effects || [])])];
  const current = wait.interaction ?? { actor: 'owner', label: nodeLabel(node), actions: Object.keys(actions) };
  function edit(fields) {
    change(() => {
      const next = structuredClone(def);
      const workflow = next.workflows[flow];
      const interaction = { ...current, ...fields };
      if (interaction.actor === 'owner') delete interaction.role;
      workflow.nodes[node.id].AWAIT.interaction = interaction;
      return next;
    });
  }
  function declare(effect, enabled) {
    change(() => {
      const next = structuredClone(def);
      next.workflows[flow].effects.allow = enabled ? [...effects, effect] : effects.filter(value => value !== effect);
      return next;
    });
  }
  return <section className="inspect-section intervention-editor">
    <h3>人为介入</h3>
    <label className="field"><span>任务名称</span>
      <input value={current.label} onChange={e => edit({ label: e.target.value })} />
    </label>
    <SelectField label="任务渠道" value={wait.channel || ''}
      options={[{value: '', label: '仅等待工作流事件'}, ...channels.map(([alias]) => ({value: alias, label: alias}))]}
      onChange={channel => change(() => {
        const next = structuredClone(def);
        const target = next.workflows[flow].nodes[node.id].AWAIT;
        if (channel) target.channel = channel;
        else delete target.channel;
        return next;
      })}/>
    <SelectField label="处理人" value={current.actor}
      options={[{ value: 'owner', label: '应用使用者' }, { value: 'reviewer', label: '独立审核员' }]}
      onChange={actor => edit(actor === 'reviewer' ? { actor, role: current.role ?? '' } : { actor })}/>
    {current.actor === 'reviewer' && <label className="field"><span>审核员角色</span>
      <input value={current.role ?? ''} onChange={e => edit({ role: e.target.value })} />
    </label>}
    <fieldset><legend>允许的操作</legend>{Object.entries(actions).map(([key, action]) =>
      <label key={key}><input type="checkbox" checked={current.actions.includes(key)}
        onChange={e => edit({ actions: e.target.checked ? [...current.actions, key] : current.actions.filter(k => k !== key) })}/>
        {action.label}<code>{key}</code>
      </label>
    )}</fieldset>
    <details><summary>本流程的等待影响声明</summary>
      <fieldset><legend>允许流程等待</legend>{waitEffects.map(effect =>
        <label key={effect}><input type="checkbox" checked={effects.includes(effect)} onChange={e => declare(effect, e.target.checked)}/>
          <code>{effect}</code></label>)}</fieldset>
    </details>
  </section>;
}

export default function Inspector({
  def,
  original,
  flow,
  graph,
  choice,
  setChoice,
  change,
  switchFlow,
  issue,
  resources,
  run,
  compiledDigest,
  showTrace,
}) {
  const [tab, setTab] = useState('inspect'),
    [insertTarget, setInsertTarget] = useState('');
  useEffect(() => {
    setTab('inspect');
  }, [choice, flow, issue]);
  const node = graph.nodes.find((n) => choice.type === 'node' && n.id === choice.id);
  const edge = graph.edges.find((e) => choice.type === 'edge' && e.id === choice.id);
  const form = def.workflows[flow].nodes;
  const goEdge = (e) => {
    setChoice({ type: 'edge', id: e.id });
    setTab('inspect');
  };
  const row = (e) => (
    <button
      type="button"
      className={'line-row' + (e.id === edge?.id ? ' active' : '')}
      key={e.id}
      aria-label={'编辑连线 ' + edgeName(e)}
      onClick={() => goEdge(e)}
    >
      <GitFork size={14} />
      <span>
        <code>{locName(e.data.locator)}</code>
        <small>
          → {e.target}
        </small>
      </span>
      <ChevronRight size={13} />
    </button>
  );
  let content;
  if (tab === 'connections')
    content = (
      <section className="inspect-section">
        <h3>
          流程连线 <em>{graph.edges.length}</em>
        </h3>
        {graph.edges.map(row)}
      </section>
    );
  else if (edge) {
    const loc = edge.data.locator,
      dest = form[edge.target],
      src = form[edge.source];
    const refOptions = referenceOptions(def, flow, edge.source, { after: true, branch: loc.branch });
    const args = (loc.branch == null ? src.next : src.cases[loc.branch]).args;
    const callOptions = [
      ...[...resources.values()]
        .filter((r) => r.kind === 'plugin' && r.status === 'bound')
        .map((r) => ({ value: r.alias, label: r.name + ' · ' + r.alias })),
      ...Object.keys(def.workflows)
        .filter((id) => id !== flow)
        .map((id) => ({ value: id, label: flowLabel(id) })),
    ];
    const target = callOptions.some((o) => o.value === insertTarget) ? insertTarget : callOptions[0]?.value;
    content = (
      <>
        <section className="inspect-hero">
          <span className="symbol match large">
            <GitFork />
          </span>
          <div>
            <small>流程连线</small>
            <h2>
              {edge.source} → {edge.target}
            </h2>
          </div>
        </section>
        <section className="inspect-section">
          <h3>连接设置</h3>
          <div className="plain-field">
            <span>输出分支</span>
            <code>{locName(loc)}</code>
          </div>
          <SelectField
            label="目标节点"
            value={edge.target}
            options={graph.nodes.map((n) => ({ value: n.id, label: nodeLabel(n) + ' · ' + n.id }))}
            onChange={(v) => change(() => setTarget(def, loc, v), { ...choice })}
          />
        </section>
        <section className="inspect-section">
          <h3>
            输入映射 <em>{Object.keys(dest.params || {}).length}</em>
          </h3>
          {Object.entries(dest.params || {}).map(([key, type]) => (
            <SelectField
              key={key}
              label={key + ' · ' + type}
              aria={'输入端口 ' + key}
              value={args[key]}
              invalid={issue?.edge?.port === key}
              options={refOptions.map((o) => o.ref)}
              onChange={(v) => change(() => setEdgeArg(def, loc, key, v))}
            />
          ))}
          {!Object.keys(dest.params || {}).length && <p className="hint">目标节点无需传入端口值。</p>}
        </section>
        {callOptions.length > 0 && (
          <section className="inspect-section">
            <h3>组合调用</h3>
            <SelectField label="调用资源" value={target} options={callOptions} onChange={setInsertTarget} />
            <Act onClick={() => change(() => insertWorkspaceCall(def, flow, loc, target, resources))}>
              <Plus size={14} />
              插入调用
            </Act>
            {canRemoveCallOnEdge(def, flow, loc) && (
              <button className="text-link" onClick={() => change(() => removeCallOnEdge(def, flow, loc))}>
                移除下游调用
              </button>
            )}
          </section>
        )}
      </>
    );
  } else if (node) {
    const data = node.data,
      spec = form[node.id],
      [kind, Icon] = kindInfo[data.kind] || ['指令', Code2];
    const call = spec.CALL,
      refs = referenceOptions(def, flow, node.id, { after: false, branch: null });
    const isModel = call && isTextModel(def.resources[call.target]);
    const promptName = typeof call?.prompt === 'string' ? call.prompt : '';
    const prompt = promptName && Object.hasOwn(def.prompts || {}, promptName) ? def.prompts[promptName] : '';
    content = (
      <>
        <section className="inspect-hero">
          <span className={'symbol large ' + data.kind}>
            <Icon size={21} />
          </span>
          <div>
            <small>{kind}</small>
            <h2>{nodeLabel(node)}</h2>
          </div>
        </section>
        <section className="inspect-section metadata">
          <h3>节点属性</h3>
          <dl>
            <dt>节点标识</dt>
            <dd>{node.id}</dd>
            <dt>指令</dt>
            <dd>{data.op}</dd>
            {call && (
              <>
                <dt>调用目标</dt>
                <dd>{call.target}</dd>
              </>
            )}
          </dl>
          {call && def.resources[call.target]?.interface && (
            <div className="interface-path">
              <Box size={14} />
              <code>{def.resources[call.target].interface}</code>
            </div>
          )}
          {data.kind === 'plugin' && (
            <p className="binding-state" data-status={data.bindingStatus}>
              {statusLabel[data.bindingStatus]}{' '}
              {resources.get(call.target)?.manifest?.version &&
                ' · v' + resources.get(call.target).manifest.version}
            </p>
          )}
          {issue?.node === node.id && issue.field === 'CALL.target' && original.resources[call?.target]?.kind === 'plugin'
            && issue.source_path?.startsWith('resources.' + call.target + '.') && (
              <button className="text-link" onClick={() => change(() => ({
                ...def, resources: { ...def.resources, [call.target]: structuredClone(original.resources[call.target]) },
              }))}>
                恢复接口 {original.resources[call.target].interface}
              </button>
            )}
          {data.kind === 'subflow' && Object.hasOwn(def.workflows, call.target) && (
            <button className="text-link" onClick={() => switchFlow(call.target)}>
              打开子流程 <ArrowUpRight size={14} />
            </button>
          )}
        </section>
        {spec.AWAIT && <InteractionEditor def={def} flow={flow} node={node} change={change}/>}
        {isModel && (
          <section className="inspect-section prompt-editor">
            <h3>
              <label htmlFor="node-business-prompt">业务提示词</label>
              {promptName && <code>{promptName}</code>}
            </h3>
            <div className="field">
              <textarea
                id="node-business-prompt"
                rows={5}
                value={typeof prompt === 'string' ? prompt : ''}
                placeholder="填写这个模型节点需要完成的任务"
                onChange={(event) => change(() => setCallPrompt(def, flow, node.id, event.target.value))}
              />
            </div>
          </section>
        )}
        {isModel && showTrace && (
          <NodeTrace
            key={JSON.stringify([run?.run_id, run?.binding?.wait_id, run?.status, flow, node.id])}
            runId={run?.run_id} flow={flow} node={node.id} compiledDigest={compiledDigest}
          />
        )}
        {call && (
          <section className="inspect-section">
            <h3>
              调用输入 <em>{data.inputs.filter((p) => p.role === 'argument').length}</em>
            </h3>
            {data.inputs
              .filter((p) => p.role === 'argument')
              .map(({ name: key }) => (
                <SelectField
                  key={key}
                  label={key}
                  aria={'调用参数 ' + key}
                  value={call.args[key] || ''}
                  invalid={issue?.field === 'CALL.args.' + key}
                  options={refs.map((o) => o.ref)}
                  onChange={(v) => change(() => setCallArg(def, flow, node.id, key, v))}
                />
              ))}
          </section>
        )}
        <section className="inspect-section">
          <h3>相关连线</h3>
          {graph.edges.filter((e) => e.source === node.id || e.target === node.id).map(row)}
        </section>
      </>
    );
  } else
    content = (
      <section className="inspect-section">
        <p className="hint">选择节点或连线以编辑其绑定。</p>
      </section>
    );
  return (
    <aside className="inspector">
      <div className="inspector-tabs">
        <button className={tab === 'inspect' ? 'current' : ''} onClick={() => setTab('inspect')}>
          <Settings2 size={14} />
          检查器
        </button>
        <button className={tab === 'connections' ? 'current' : ''} onClick={() => setTab('connections')}>
          <GitFork size={14} />
          连线
        </button>
      </div>
      <div className="inspector-body">
        {issue && (
          <div className="inline-error" role="alert">
            <CircleAlert size={16} />
            <span>{issue.message}<code className="issue-place">{diagnosticPlace(issue)}</code></span>
          </div>
        )}
        {content}
      </div>
    </aside>
  );
}
