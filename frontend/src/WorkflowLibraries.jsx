import { useEffect, useState } from 'react';
import { Modal } from './WorkspaceApps.jsx';
import { Act, SelectField, api } from './shared.jsx';
import { insertCallOnEdge } from './graph.mjs';

function placements(def, id) {
  const flow = def.workflows[id];
  return Object.entries(flow.nodes).flatMap(([node, spec]) => {
    const edges = spec.MATCH ? Object.entries(spec.cases || {}) : [[null, spec.next]];
    return edges.filter(([, edge]) => edge && Object.hasOwn(flow.nodes, edge.to)).map(([branch, edge]) =>
      ({ node, branch, workflow: id, label: node + (branch ? '.' + branch : '') + ' → ' + edge.to }));
  });
}

function createFirstCall(def, flow, target) {
  const entry = def.workflows[flow], selected = def.workflows[target];
  if (selected.requires_event || typeof selected.output !== 'string') throw new Error('此导出需要已有的上下文。请选择「仅加入草稿」。');
  const args = {};
  for (const [port, kind] of Object.entries(selected.inputs)) {
    const inputs = Object.keys(entry.inputs).filter(name => entry.inputs[name] === kind ||
      (entry.inputs[name] === 'NonemptyText' && kind === 'Text'));
    const source = inputs.includes(port) ? port : inputs.length === 1 ? inputs[0] : null;
    if (source) args[port] = '$in.' + source;
  }
  entry.entry = 'call_library';
  entry.output = selected.output;
  entry.nodes = {
    call_library: { CALL: { target, args }, next: { to: 'result', args: { value: '$out' } } },
    result: { params: { value: selected.output }, RETURN: '$value' },
  };
  return def;
}

export default function WorkflowLibraries({ def, apiBase, onApply, close, flow = def.application.entry }) {
  const [rows, setRows] = useState(null), [choice, setChoice] = useState(''), [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const empty = Object.keys(def.workflows[flow].nodes).length === 0;
  const links = placements(def, flow);
  const [placement, setPlacement] = useState(empty ? 'first' : 'add');
  useEffect(() => {
    const controller = new AbortController();
    api(apiBase + '/libraries', undefined, 'canvas', controller.signal).then(({ libraries }) =>
      setRows(libraries.flatMap(item => Object.keys(item.exports).map(name => ({
        value: JSON.stringify([item.package, name]), label: item.package + ' / ' + name,
        package: item.package, name, digest: item.digest
      }))))).catch(e => { if (!controller.signal.aborted) setError(e.message); });
    return () => controller.abort();
  }, [apiBase]);
  const selected = rows?.find(row => row.value === choice) || rows?.[0];
  async function add() {
    if (busy || !selected) return;
    setBusy(true); setError('');
    try {
      const linked = await api(apiBase + '/libraries/materialize', { definition: def, package: selected.package,
        export: selected.name, digest: selected.digest });
      let updated = linked.definition;
      if (placement === 'first') updated = createFirstCall(updated, flow, linked.target);
      if (placement.startsWith('edge-')) updated = insertCallOnEdge(updated, flow, links[Number(placement.slice(5))], linked.target);
      onApply(updated);
      close();
    } catch (e) { setError(e.message); } finally { setBusy(false); }
  }
  return <Modal title="工作流库" close={() => { if (!busy) close(); }}>
    {selected ? <div className="text-form">
      <SelectField label="已安装的公开入口" options={rows} value={selected.value} onChange={setChoice}/>
      <SelectField label="加入方式" value={placement} options={[
        {value: 'add', label: '仅加入草稿'},
        ...(empty ? [{value: 'first', label: '作为首个调用并返回结果'}] : []),
        ...links.map((link, index) => ({value: 'edge-' + index, label: '插入 ' + link.label})),
      ]} onChange={setPlacement}/>
      <Act className="primary" disabled={busy} onClick={add}>加入工作流</Act>
    </div> : <p role="status">{rows ? '此工作空间还没有已安装的工作流库。' : '正在读取工作流库…'}</p>}
    {error && <p role="alert" className="inline-error">{error}</p>}
  </Modal>;
}
