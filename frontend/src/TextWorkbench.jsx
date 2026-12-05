import { useEffect, useRef, useState } from 'react';
import { CircleCheck, Cpu, FileInput, GitBranch, Layers3, Link2, PackageCheck, Play, Plug, Plus, Save, Undo2, X } from 'lucide-react';
import { Act, Mini, SelectField, api } from './shared.jsx';
import { Modal, WorkspaceApps } from './WorkspaceApps.jsx';
import ParseDialog from './ParseDialog.jsx';
import WorkflowLibraries from './WorkflowLibraries.jsx';
import PresentationEditor from './PresentationEditor.jsx';
import WorkspacePlugins from './WorkspacePlugins.jsx';
import WorkspaceModel from './WorkspaceModel.jsx';
import GenericTrialDialog from './GenericTrialDialog.jsx';
import ReleaseDialog from './ReleaseDialog.jsx';
import TrialExport from './TrialExport.jsx';
import InstructionCanvas from './InstructionCanvas.jsx';
import TextBoard, { cardNames } from './TextBoard.jsx';
import { isTextModel } from './graph.mjs';
import { addTextNode, entryFlow, entryId, fitsTextCanvas, removeTextNode, removeWire, textCards, textConnections, textRecordTypes, wireTextNodes } from './textGraph.mjs';
import './text-workbench.css';

const kinds = ['model', 'rule', 'return', 'revision'];
const suggestedIds = { model: 'model', rule: 'check', return: 'result', revision: 'revision' };
const ellipsis = (value = '') => value.slice(0, 8);

function CreateNode({ def, catalog, kind, close, onAdd }) {
  const modelCall = kind === 'model' || kind === 'revision';
  const rules = catalog.plugins.filter(p => p.types[p.output]?.enum?.length &&
    Object.values(p.inputs).every(t => ['Text', 'NonemptyText'].includes(t)))
    .flatMap(plugin => plugin.bindings.map(alias => ({ alias, plugin })));
  const models = catalog.plugins.filter(isTextModel).flatMap(plugin => plugin.bindings.map(alias => ({ alias, plugin })));
  for (const [alias, resource] of Object.entries(def.resources)) {
    if (resource.kind === 'core.text') models.push({ alias });
  }
  const plugins = modelCall ? models : rules;
  const records = textRecordTypes(def);
  let suggested = suggestedIds[kind], i = 1;
  while (Object.hasOwn(entryFlow(def).nodes, suggested)) suggested = suggestedIds[kind] + ++i;
  const [id, setId] = useState(suggested), [field, setField] = useState('text');
  const [record, setRecord] = useState(records[0] || ''), [alias, setAlias] = useState(plugins[0]?.alias || '');
  const [prompt, setPrompt] = useState(kind === 'revision' ? '依据当前原稿和用户补充的修订说明修改正文，保留其他内容。' : '');
  const [error, setError] = useState('');
  function add(event) {
    event.preventDefault();
    try {
      onAdd(addTextNode(def, kind, { id, field, record, alias, prompt, plugin: plugins.find(p => p.alias === alias)?.plugin }), id);
    } catch (e) { setError(e.message); }
  }
  return <Modal title={'添加' + cardNames[kind]} close={close} icon={Plus}>
    <form className="text-form" onSubmit={add}>
      <label className="field">节点标识<input autoFocus required value={id} onChange={e => setId(e.target.value)} /></label>
      {(kind === 'rule' || modelCall) && <SelectField label={modelCall ? '文本模型插件' : '规则插件'} value={alias}
        options={plugins.map(row => ({ value: row.alias, label: (row.plugin?.name || '文本模型') + ' · ' + row.alias }))} onChange={setAlias} />}
      {modelCall && !plugins.length && <p className="hint">请在「工作空间插件」中绑定文本模型。</p>}
      {kind === 'rule' && !plugins.length && <p className="hint">请在「工作空间插件」中绑定具有枚举输出的文本规则。</p>}
      {['rule', 'revision'].includes(kind) && <SelectField label="稿件类型" value={record} options={records} onChange={setRecord} />}
      {kind === 'model' && <label className="field">输出字段<input required value={field} onChange={e => setField(e.target.value)} /></label>}
      {['model', 'revision'].includes(kind) && <label className="field">{kind === 'model' ? '业务提示词' : '修订提示词'}
        <textarea rows={4} required value={prompt} onChange={e => setPrompt(e.target.value)} /></label>}
      <Act className="primary" type="submit" disabled={(kind === 'rule' || modelCall) && !alias}>添加节点</Act>
    </form>
    {error && <p className="inline-error" role="alert">{error}</p>}
  </Modal>;
}

function PortWiring({ cards, connect }) {
  const sources = cards.filter(c => c.outputs.length), targets = cards.filter(c => c.inputs.length);
  const [from, setFrom] = useState(''), [out, setOut] = useState(''), [to, setTo] = useState(''), [into, setInto] = useState('');
  const source = sources.find(c => c.id === from) || sources[0];
  const allowed = targets.filter(c => c.id !== source?.id);
  const target = allowed.find(c => c.id === to) || allowed[0];
  const outlet = source?.outputs.includes(out) ? out : source?.outputs[0];
  const inlet = target?.inputs.includes(into) ? into : target?.inputs[0];
  const names = items => items.map(c => ({ value: c.id, label: c.kind === 'input' ? '应用输入' : c.id }));
  return <div className="text-wiring">
    <div className="form-columns">
      <SelectField label="连线起点" value={source?.id || ''} options={names(sources)} onChange={v => {setFrom(v); setOut('');}}/>
      <SelectField label="输出端口" value={outlet || ''} options={source?.outputs || []} onChange={setOut}/>
      <SelectField label="连线终点" value={target?.id || ''} options={names(allowed)} onChange={v => {setTo(v); setInto('');}}/>
      <SelectField label="输入端口" value={inlet || ''} options={target?.inputs || []} onChange={setInto}/>
    </div>
    <Act disabled={!target || !outlet || !inlet} onClick={() => connect(source.id, outlet, target.id, inlet)}>
      <Link2 size={14}/>连接端口</Act>
  </div>;
}

export default function TextWorkbench({ initial, apiBase }) {
  const [def, setDef] = useState(initial.definition), [catalog, setCatalog] = useState(initial.catalog);
  const [dirty, setDirty] = useState(false), [compiled, setCompiled] = useState(null), [error, setError] = useState('');
  const [diagnostic, setDiagnostic] = useState(null), [notice, setNotice] = useState('');
  const [selected, setSelected] = useState(entryId), [modal, setModal] = useState('');
  const [busy, setBusy] = useState(false), [refreshing, setRefreshing] = useState(false);
  const [history, setHistory] = useState([]), [trialId, setTrialId] = useState(''), [trialSource, setTrialSource] = useState(null);
  const [publishChoice, setPublishChoice] = useState(null);
  const [openedRun, setOpenedRun] = useState(null);
  const revision = useRef(initial.revision), current = useRef(def), operation = useRef(false);
  const [compact, setCompact] = useState(() => fitsTextCanvas(initial.definition));
  const cards = compact ? textCards(def) : [], wires = compact ? textConnections(def) : [], flow = entryFlow(def);
  const card = cards.find(c => c.id === selected);
  const chosen = history.find(r => r.run_id === trialId);
  const title = def.application.title || initial.title || def.application.id;
  useEffect(() => { document.title = title + ' · Orchpact 工作流画布'; }, [title]);
  const [historyError, setHistoryError] = useState('');
  const [page, setPage] = useState({ cursor: null }), [nextPage, setNextPage] = useState(null);
  const [readingPage, setReadingPage] = useState(false);
  useEffect(() => {
    const abort = new AbortController();
    setReadingPage(true); setHistoryError('');
    const path = apiBase + '/trials' + (page.cursor ? '?cursor=' + encodeURIComponent(page.cursor) : '');
    api(path, undefined, 'canvas', abort.signal).then(({ runs, next_cursor }) => {
      if (abort.signal.aborted) return;
      setHistory(old => [...old, ...runs.filter(r => !old.some(row => row.run_id === r.run_id))]);
      setTrialId(old => old || runs[0]?.run_id || '');
      setNextPage(next_cursor);
    }).catch(e => { if (!abort.signal.aborted) setHistoryError(e.message); })
      .finally(() => { if (!abort.signal.aborted) setReadingPage(false); });
    return () => abort.abort();
  }, [apiBase, page]);

  useEffect(() => {
    if (!dirty) return;
    const warn = e => { e.preventDefault(); e.returnValue = ''; };
    window.addEventListener('beforeunload', warn);
    return () => window.removeEventListener('beforeunload', warn);
  }, [dirty]);

  function edit(updated) {
    current.current = updated; setDef(updated); setDirty(true); setCompiled(null);
    setError(''); setNotice(''); setDiagnostic(null);
  }
  function mutate(fn) {
    try { edit(fn()); } catch (e) { setError(e.message); }
  }
  function connect(...args) { mutate(() => wireTextNodes(def, ...args)); }

  async function persist(compile) {
    if (operation.current) return;
    operation.current = true; setBusy(true); setNotice(''); setError(''); setDiagnostic(null);
    const snapshot = def;
    try {
      if (dirty) {
        const reply = await api(apiBase + '/draft', { definition: snapshot, revision: revision.current });
        revision.current = reply.revision;
        if (current.current === snapshot) setDirty(false);
      }
      if (compile && current.current === snapshot) {
        const result = await api(apiBase + '/compile', { definition: snapshot });
        if (current.current === snapshot) { setCompiled(result); setNotice('编译通过 · ' + ellipsis(result.program_sha256)); }
      }
    } catch (e) {
      if (current.current === snapshot) {
        setError(e.message); const detail = e.details?.diagnostics?.[0] || e.details?.diagnostic;
        if (detail) {
          setDiagnostic(detail);
          const node = cards.find(c => c.id === detail.node || c.children?.includes(detail.node));
          if (node) setSelected(node.id);
        }
      }
    } finally { operation.current = false; setBusy(false); }
  }
  async function refresh() {
    setRefreshing(true);
    try { setCatalog(await api(apiBase + '/plugins')); } catch(e) { setError(e.message); } finally { setRefreshing(false); }
  }

  function startTrial() {
    if (!compiled) return;
    setOpenedRun(null); setTrialSource({ definition: def, compiled }); setModal('trial');
  }
  function remember(view) {
    const row = { run_id: view.run_id, program_sha256: trialSource.compiled.program_sha256, status: view.status };
    setHistory(old => [row, ...old.filter(r => r.run_id !== row.run_id)]);
    setTrialId(row.run_id);
  }
  async function viewTrial() {
    if (!chosen || operation.current) return;
    operation.current = true; setBusy(true); setError('');
    try {
      const saved = await api(apiBase + '/runs/' + encodeURIComponent(chosen.run_id));
      if (saved.run_id !== chosen.run_id) throw new Error('服务返回了另一条试运行记录。');
      setOpenedRun(saved);
      setTrialSource({ definition: null, compiled: { program_sha256: chosen.program_sha256 } });
      setModal('last-trial');
    } catch (e) { setError(e.message); }
    finally { operation.current = false; setBusy(false); }
  }
  const showPlugins = () => { setModal('plugins'); refresh(); };
  const footer = (dirty ? '有未保存的修改' : '草稿已保存') + (notice && ' · ' + notice);
  return <div className="workbench text-workbench">
    <header className="topbar">
      <div className="brand"><picture><source media="(prefers-color-scheme: dark)" srcSet="/assets/logo-dark.svg"/>
        <img src="/assets/logo.svg" alt="Orchpact"/></picture></div>
      <span className="header-rule"/>
      <button className="text-directory-link" onClick={() => setModal('apps')}><Layers3 size={15}/>工作空间应用</button>
      <div className="header-actions">
        <Act onClick={() => setModal('model-settings')} aria-label="工作空间模型设置"><Cpu size={15}/>模型</Act>
        <Act onClick={() => setModal('parse')} disabled={!initial.parser?.available && !catalog.plugins.some(p => isTextModel(p) && p.bindings.length)}>描述流程</Act>
        <Act onClick={() => setModal('libraries')}>工作流库</Act>
        <Act onClick={() => setModal('appearance')}>应用外观</Act>
        <Act onClick={showPlugins} aria-label="工作空间插件"><Plug size={15}/>插件</Act>
        <Act onClick={() => persist(false)} disabled={busy || !dirty}><Save size={15}/>保存草稿</Act>
        <Act onClick={() => persist(true)} disabled={busy}><CircleCheck size={15}/>编译校验</Act>
        <Act className="primary" onClick={startTrial} disabled={!compiled || busy}><Play size={15}/>试运行</Act>
      </div>
    </header>
    <div className="text-canvas-layout">
      <aside className="text-library">
        <div className="text-heading"><h1>{title}</h1><code>{def.application.id}</code></div>
        {compact && <><h2>节点</h2>
        <nav>{[Plus, GitBranch, FileInput, Undo2].map((Icon, i) => <button key={kinds[i]} onClick={() => setModal('add-' + kinds[i])}>
          <Icon size={16}/>添加{cardNames[kinds[i]]}</button>)}</nav></>}
        <h2>试运行记录</h2>
        {historyError && <p className="inline-error" role="alert">{historyError}</p>}
        {history.length ? <>
          <SelectField label="选择试运行" value={trialId} options={history.map(r => ({ value: r.run_id,
            label: ellipsis(r.run_id) + ' · ' + ({ completed:'已完成', waiting:'等待输入', running:'未完成' }[r.status] || r.status) }))} onChange={setTrialId}/>
          <Act onClick={() => setPublishChoice({...chosen, side:'选中'})} disabled={!['completed','waiting'].includes(chosen?.status)}>
            <PackageCheck size={14}/>发布试运行快照</Act>
          {chosen && <TrialExport key={chosen.run_id} trial={chosen} apiBase={apiBase}/>}
          <button className="text-link" disabled={busy || !chosen} onClick={viewTrial}>查看所选试运行</button>
          {nextPage && <button className="text-link" disabled={readingPage} onClick={() => setPage({ cursor: nextPage })}>
            {readingPage ? '读取中…' : '加载更早的试运行'}</button>}
        </> : <p className="hint">完成试运行后可在这里确认发布。</p>}
      </aside>
      {compact ? <><main className="text-surface"><header><h2>工作流画布</h2><code>{def.application.entry}</code></header>
        <div className="text-board"><TextBoard def={def} cards={cards} wires={wires} onWire={connect} selected={selected} onSelect={setSelected}/></div>
        <footer role="status">{footer}</footer>
      </main>
      <aside className="text-inspector">
        <h2>端口接线</h2>
        <PortWiring cards={cards} connect={connect}/>
        {error && <p role="alert" className="inline-error">{diagnostic?.node && <code>{diagnostic.node} · </code>}{error}</p>}
        {card && <section><h2>{cardNames[card.kind]}<code>{card.id}</code></h2>
          {card.kind === 'input' && Object.keys(flow.inputs).map(name => <label className="field" key={name}>{name} 显示名称
            <input value={def.application.input_labels?.[name] || ''} onChange={e => {
              const updated = structuredClone(def); updated.application.input_labels ||= {};
              updated.application.input_labels[name] = e.target.value; edit(updated);
            }}/></label>)}
          {card.promptKey && <label className="field">{card.kind === 'revision' ? '修订提示词' : '业务提示词'}
            <textarea rows={6} value={def.prompts[card.promptKey]} onChange={e => {
              const updated = structuredClone(def); updated.prompts[card.promptKey] = e.target.value; edit(updated);
            }}/></label>}
          {card.kind !== 'input' && <button className="text-link" onClick={() => { mutate(() => removeTextNode(def, card.id)); setSelected(entryId); }}>移除节点</button>}
        </section>}
        {wires.length > 0 && <section><h2>已连接</h2><ul className="text-wire-list">{wires.map(wire =>
          <li key={JSON.stringify(wire)}><code>{wire.from === entryId ? '输入' : wire.from}.{wire.outlet} → {wire.to}.{wire.inlet}</code>
            <Mini label={'移除连线 ' + wire.from + ' ' + wire.outlet + ' ' + wire.to} onClick={() => mutate(() => removeWire(def, wire))}><X size={12}/></Mini>
          </li>)}</ul></section>}
      </aside></> : <InstructionCanvas def={def} original={initial.definition} mutate={mutate} catalog={catalog}
        diagnostic={diagnostic} error={error} footer={footer}/>}
    </div>
    {modal.startsWith('add-') && <CreateNode def={def} catalog={catalog} kind={modal.slice(4)} close={() => setModal('')}
      onAdd={(updated, id) => { edit(updated); setSelected(id); setModal(''); }}/>}
    {modal === 'parse' && <ParseDialog workspace={catalog.workspace_id} definition={def} mode={initial.parser?.mode}
      apiBase={apiBase} close={() => setModal('')} adopt={result => {
        edit(result.definition);
        setCompact(fitsTextCanvas(result.definition));
        setSelected(entryId);
        setDiagnostic(result.diagnostics?.[0] || null);
        setError(result.diagnostics?.[0]?.message || '');
        setModal('');
      }}/>}
    {modal === 'libraries' && <WorkflowLibraries def={def} apiBase={apiBase} onApply={updated => { edit(updated); setCompact(false); }} close={() => setModal('')}/>}
      {modal === 'appearance' && <PresentationEditor def={def} save={edit} close={() => setModal('')}/>}
    {modal === 'apps' && <WorkspaceApps close={() => setModal('')}/>}
    {modal === 'plugins' && <WorkspacePlugins def={def} catalog={catalog} apiBase={apiBase} refresh={refresh} refreshing={refreshing}
      update={setCatalog} close={() => setModal('')}/>}
    {modal === 'model-settings' && <WorkspaceModel workspace={catalog.workspace_id} apply={() => {}} close={() => setModal('')}/>}
    {(modal === 'trial' || modal === 'last-trial') && <GenericTrialDialog catalog={catalog} appId={def.application.id} title={title} apiBase={apiBase}
      definition={trialSource.definition} compiled={trialSource.compiled} savedRun={modal === 'last-trial' ? openedRun : null}
      close={() => setModal('')} onRun={remember}/>}
    {publishChoice && <ReleaseDialog appId={def.application.id} apiBase={apiBase} trial={publishChoice} close={() => setPublishChoice(null)}/>}
  </div>;
}
