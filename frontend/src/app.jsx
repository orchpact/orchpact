import { useEffect, useMemo, useRef, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { ReactFlowProvider } from '@xyflow/react';
import {
  ArrowDownToLine,
  ArrowRight,
  Box,
  Braces,
  ChevronRight,
  CircleAlert,
  CircleCheck,
  CircleDot,
  Cpu,
  FileText,
  History,
  Layers3,
  LoaderCircle,
  PackageCheck,
  Play,
  Plug,
  Settings2,
  SquareTerminal,
  TextCursorInput,
  Undo2,
  Waypoints,
  Workflow,
  X,
} from 'lucide-react';
import { graphFor, connectPorts, edgeId, canDrawDraft } from './graph.mjs';
import { flowLabel, download, api, Act, Mini } from './shared.jsx';
import Board from './Board.jsx';
import Inspector from './Inspector.jsx';
import RunDialog from './RunDialog.jsx';
import GenericTrialDialog from './GenericTrialDialog.jsx';
import TrialHistory from './TrialHistory.jsx';
import TextWorkbench from './TextWorkbench.jsx';
import { WorkspaceApps } from './WorkspaceApps.jsx';
import ParseDialog from './ParseDialog.jsx';
import ReleaseDialog from './ReleaseDialog.jsx';
import WorkspaceModel from './WorkspaceModel.jsx';
import WorkspacePlugins from './WorkspacePlugins.jsx';
import { workspaceResources, statusLabel } from './pluginCatalog.mjs';
import '@xyflow/react/dist/style.css';
import './canvas.css';
import './trial-history.css';

const cacheVersion = 'orchpact:canvas:v1:';
const cacheKey = (def, workspace, suffix) =>
  cacheVersion + JSON.stringify([workspace, def.application.id, def.application.entry, suffix]);
function readCache(key, fallback) {
  try {
    return JSON.parse(localStorage.getItem(key)) ?? fallback;
  } catch {
    return fallback;
  }
}
function writeCache(key, value) {
  try {
    localStorage.setItem(key, JSON.stringify(value));
    return true;
  } catch {
    return false;
  }
}

function Workbench({ original, initialCatalog, parser: initialParser, genericTrials }) {
  const [parser, setParser] = useState(initialParser);
  const [catalog, setCatalog] = useState(initialCatalog);
  const [refreshing, setRefreshing] = useState(false);
  const catalogEpoch = useRef(0);
  const workspace = initialCatalog.workspace_id;
  async function refreshCatalog() {
    const epoch = ++catalogEpoch.current;
    setRefreshing(true);
    try {
      const fresh = await api('/api/plugins');
      if (fresh.workspace_id !== workspace) throw new Error('工作空间已切换，请重新加载画布。');
      if (epoch === catalogEpoch.current) setCatalog(fresh);
    } catch (e) {
      if (epoch === catalogEpoch.current) setNotice(e.message);
    } finally {
      if (epoch === catalogEpoch.current) setRefreshing(false);
    }
  }
  function acceptCatalog(fresh) {
    ++catalogEpoch.current;
    setRefreshing(false);
    setCatalog(fresh);
  }
  const [def, setDef] = useState(() => {
    const cache = readCache(cacheKey(original, workspace, 'source'), null);
    return canDrawDraft(cache, original) ? cache : original;
  });
  const [flow, setFlow] = useState(def.application.entry),
    [choice, setChoice] = useState({
      type: 'node',
      id: def.workflows[flow].nodes.render ? 'render' : def.workflows[flow].entry,
    });
  const [layout, setLayout] = useState(() => readCache(cacheKey(original, workspace, 'layout'), {})),
    [wiring, setWiring] = useState(false),
    [previousDraft, setPreviousDraft] = useState(null),
    [compiled, setCompiled] = useState(null),
    [compiling, setCompiling] = useState(false),
    [diagnostics, setDiagnostics] = useState([]),
    [notice, setNotice] = useState(''),
    [modal, setModal] = useState(''),
    [run, setRun] = useState(null),
    [mobileInspector, showInspector] = useState(false);
  const token = useRef(0),
    runToken = useRef(0),
    trialInputs = useRef(null),
    submitted = useRef(null),
    workRef = useRef(def);
  const resources = useMemo(() => workspaceResources(def, catalog), [def, catalog]);
  const graph = useMemo(() => {
    const graph = graphFor(def, flow);
    for (const node of graph.nodes) {
      const resource = resources.get(node.data.target);
      if (resource?.kind === 'plugin') {
        node.data.bindingStatus = resource.status;
        if (resource.manifest) node.data.title = resource.name;
      }
    }
    return graph;
  }, [def, flow, resources]);
  const issue = diagnostics.find((d) => (d.edge?.workflow || d.workflow) === flow);
  useEffect(() => {
    const saved = readCache(cacheKey(original, workspace, 'last-run'), null),
      epoch = runToken.current;
    if (saved)
      api('/api/runs/' + encodeURIComponent(saved))
        .then((r) => {
          if (runToken.current === epoch) setRun(r);
        })
        .catch(() => {});
  }, [original, workspace]);
  function remember(r) {
    ++runToken.current;
    setRun(r);
    writeCache(cacheKey(original, workspace, 'last-run'), r.run_id);
  }
  function change(fn, selection) {
    try {
      const updated = fn();
      if (!updated || updated === def) return;
      setPreviousDraft(null);
      workRef.current = updated;
      ++token.current;
      setCompiling(false);
      setCompiled(null);
      setDiagnostics([]);
      setDef(updated);
      setNotice(
        writeCache(cacheKey(original, workspace, 'source'), updated)
          ? ''
          : '浏览器存储不可用，请导出定义以保留改动。',
      );
      if (selection) setChoice(selection);
    } catch (e) {
      setNotice(e.message);
    }
  }
  function select(selection) {
    setChoice(selection);
    showInspector(true);
  }
  function switchFlow(id) {
    setFlow(id);
    setChoice({
      type: 'node',
      id:
        id === original.application.entry && def.workflows[id].nodes.render
          ? 'render'
          : def.workflows[id].entry,
    });
    setNotice('');
    showInspector(false);
  }
  function locate(d, source = def) {
    const name = d.edge?.workflow || d.workflow;
    if (!Object.hasOwn(source.workflows, name)) {
      setNotice([d.message, d.source_path].filter(Boolean).join(' · '));
      return;
    }
    setFlow(name);
    if (d.edge) select({ type: 'edge', id: edgeId(d.edge) });
    else if (d.node && Object.hasOwn(source.workflows[name].nodes, d.node)) select({ type: 'node', id: d.node });
  }
  function loadDraft(draft, issues, receipt) {
    const entry = draft.application.entry;
    change(() => draft, { type: 'node', id: draft.workflows[entry].entry });
    setFlow(entry);
    setWiring(false);
    setCompiled(receipt);
    setDiagnostics(issues);
    if (issues.length) locate(issues[0], draft);
    else showInspector(false);
  }
  function adoptParsed(result) {
    const prior = workRef.current;
    setModal('');
    loadDraft(result.definition, result.diagnostics,
      result.program_sha256 && !result.diagnostics.length ? result : null);
    setPreviousDraft(prior);
  }
  async function validate() {
    const revision = ++token.current,
      compilingDef = def;
    setCompiling(true);
    setNotice('');
    setDiagnostics([]);
    setCompiled(null);
    try {
      const result = await api('/api/compile', { definition: compilingDef });
      if (revision !== token.current || workRef.current !== compilingDef) return;
      setCompiled(result);
    } catch (e) {
      if (revision !== token.current) return;
      if (e.details?.diagnostics?.length) {
        setDiagnostics(e.details.diagnostics);
        locate(e.details.diagnostics[0]);
      } else setNotice(e.message);
    } finally {
      if (revision === token.current) setCompiling(false);
    }
  }
  function initialRun() {
    if (!compiled) return;
    refreshCatalog();
    submitted.current = { definition: def, compiled, initialInputs: trialInputs.current };
    trialInputs.current = null;
    setModal('start');
  }
  function reuseTrialInputs(inputs) {
    trialInputs.current = inputs;
    if (compiled) initialRun();
    else {
      setModal('');
      setNotice('已选用历史输入。编译通过后，点击「运行工作流」即可查看并提交。');
    }
  }
  function handleConnect(connection) {
    change(() => connectPorts(def, flow, connection));
  }
  function handleReconnect(old, c) {
    if (c.source !== old.source || c.sourceHandle !== old.sourceHandle) {
      setNotice('每条流程连线属于一个固定的输出分支。请从新的输出端口建立连接。');
      return;
    }
    change(() => connectPorts(def, flow, c), { type: 'edge', id: old.id });
  }
  function savePosition(id, position) {
    const next = { ...layout, [flow]: { ...layout[flow], [id]: position } };
    setLayout(next);
    writeCache(cacheKey(original, workspace, 'layout'), next);
  }
  function openPlugins() {
    setModal('plugins');
    refreshCatalog();
  }
  function chooseResource(alias) {
    const owners = [flow, ...Object.keys(def.workflows).filter((id) => id !== flow)];
    for (const wf of owners) {
      const id = Object.keys(def.workflows[wf].nodes).find(
        (id) => def.workflows[wf].nodes[id].CALL?.target === alias,
      );
      if (id) {
        setFlow(wf);
        select({ type: 'node', id });
        return;
      }
    }
    openPlugins();
  }
  const codeStatus = compiling
    ? '校验中'
    : compiled
      ? '编译通过'
      : diagnostics.length
        ? '编译失败'
        : '待编译';
  return (
    <div className="workbench">
      <header className="topbar">
        <div className="brand">
          <picture>
            <source media="(prefers-color-scheme: dark)" srcSet="/assets/logo-dark.svg" />
            <img src="/assets/logo.svg" alt="Orchpact" />
          </picture>
        </div>
        <span className="header-rule" />
        <span className="crumb">
          <button className="text-directory-link" aria-label="工作空间应用" onClick={() => setModal('apps')}>
            <Layers3 size={15}/><span>工作空间应用</span>
          </button>
          <ChevronRight size={13} /> <strong>报告助手</strong>
        </span>
        <div className="header-actions">
          <Act className="model-control" aria-label="工作空间模型设置" title="工作空间模型设置" onClick={() => setModal('model')}>
            <Cpu size={15} /><span>模型设置</span>
          </Act>
          <Act className="plugins-control" aria-label="工作空间插件" title="工作空间插件" onClick={openPlugins}>
            <Plug size={15} />
            <span>插件</span>
          </Act>
          <Act
            className="export"
            onClick={() =>
              download(
                new Blob([JSON.stringify(def, null, 2) + '\n'], { type: 'application/json' }),
                'report-assistant.json',
              )
            }
          >
            <ArrowDownToLine size={15} />
            <span>导出定义</span>
          </Act>
          <Act onClick={validate} disabled={compiling}>
            {compiling ? <LoaderCircle className="spin" size={15} /> : <CircleCheck size={15} />}编译校验
          </Act>
          <Act
            aria-label="运行工作流"
            className="run-control"
            onClick={initialRun}
            disabled={!compiled}
            title={!compiled ? '先编译校验当前定义' : '运行当前编译产物'}
          >
            <Play size={15} />
            <span>运行工作流</span>
          </Act>
          <Act
            className="primary release-control"
            aria-label="应用发布"
            title="应用发布"
            onClick={() => setModal('releases')}
          >
            <PackageCheck size={15} /><span>应用发布</span>
          </Act>
        </div>
      </header>
      <section className="workspace">
        <aside className="navigator">
          <div className="app-title">
            <span className="app-icon">
              <FileText size={22} />
            </span>
            <div>
              <h1>报告助手</h1>
              <code>{def.application.id}</code>
            </div>
          </div>
          <div className="nav-section">
            <h2>
              工作流 <span>{Object.keys(def.workflows).length}</span>
            </h2>
            {Object.keys(def.workflows).map((id) => (
              <button
                className={'nav-row' + (flow === id ? ' current' : '')}
                aria-current={flow === id ? 'page' : undefined}
                aria-label={'打开工作流 ' + id}
                key={id}
                onClick={() => switchFlow(id)}
              >
                {id === def.application.entry ? <Waypoints size={16} /> : <Workflow size={16} />}
                <span>
                  {flowLabel(id)}
                  <small>{id}</small>
                </span>
                {flow === id && <ChevronRight size={14} />}
              </button>
            ))}
          </div>
          <div className="nav-section resources">
            <h2>
              工作空间资源 <span>{resources.size}</span>
            </h2>
            {[...resources].map(([alias, r]) => (
              <button key={alias} className="nav-row" onClick={() => chooseResource(alias)}>
                {r.kind === 'plugin' ? <Box size={16} /> : <SquareTerminal size={16} />}
                <span>
                  {r.name}
                  <small>
                    {alias}
                    {r.kind === 'plugin' ? ' · ' + statusLabel[r.status] : ''}
                  </small>
                </span>
              </button>
            ))}
          </div>
          <div className="nav-foot">
            <Braces size={15} />
            <code>{def.format}</code>
          </div>
        </aside>
        <main className="editor">
          <div className="canvas-heading">
            <div>
              <span className="heading-category">工作流画布</span>
              <h2>{flowLabel(flow)}</h2>
            </div>
            <div className="graph-count">
              <span>{graph.nodes.length} 个节点</span>
              <b>·</b>
              <span>{graph.edges.length} 条连线</span>
            </div>
            <Act className="parse-control" disabled={!parser?.available} title={parser?.available ? "描述流程" : "宿主尚未配置流程解析模型"} onClick={() => setModal('parse')}>
              <TextCursorInput size={15} />描述流程
            </Act>
            <button
              className="mobile-inspect"
              onClick={() => showInspector(!mobileInspector)}
              aria-label="切换检查器"
            >
              <Settings2 size={17} />
            </button>
          </div>
          <ReactFlowProvider key={flow}>
            <Board
              flow={flow}
              flowDefinition={def.workflows[flow]}
              graph={graph}
              positions={layout[flow] || {}}
              savePosition={savePosition}
              choice={choice}
              setChoice={select}
              wiring={wiring}
              setWiring={setWiring}
              issue={issue}
              connect={handleConnect}
              reconnect={handleReconnect}
            />
          </ReactFlowProvider>
          <footer className="status-bar" aria-live="polite">
            <span className={'compile-status ' + (compiled ? 'valid' : diagnostics.length ? 'invalid' : '')}>
              {compiled ? (
                <CircleCheck size={14} />
              ) : diagnostics.length ? (
                <CircleAlert size={14} />
              ) : (
                <CircleDot size={14} />
              )}{' '}
              {codeStatus}
            </span>
            {compiled && (
              <code>
                {compiled.instruction_count} 条指令 · {compiled.program_sha256.slice(0, 8)}
              </code>
            )}
            {diagnostics.length > 0 && (
              <button onClick={() => locate(diagnostics[0])}>
                定位错误 <ArrowRight size={12} />
              </button>
            )}
            {previousDraft && (
              <button onClick={() => loadDraft(previousDraft, [], null)}><Undo2 size={13} />撤销载入</button>
            )}
            <button className="last-run" onClick={() => setModal('history')}>
              <History size={13} />试运行历史
            </button>
            {run && (
              <button onClick={() => setModal('existing')}>
                <Play size={12} />
                最近运行
              </button>
            )}
          </footer>
        </main>
        <div className={'inspector-wrap' + (mobileInspector ? ' mobile-open' : '')}>
          <button className="mobile-close" aria-label="收起检查器" onClick={() => showInspector(false)}>
            <X size={15} />
          </button>
          <Inspector
            def={def}
            original={original}
            flow={flow}
            graph={graph}
            choice={choice}
            setChoice={select}
            change={change}
            switchFlow={switchFlow}
            issue={issue}
            resources={resources}
            run={run}
            compiledDigest={compiled?.program_sha256}
            showTrace={!modal}
          />
        </div>
      </section>
      {notice && (
        <div className="toast" role="alert">
          <CircleAlert size={16} />
          {notice}
          <Mini label="关闭提示" onClick={() => setNotice('')}>
            <X size={13} />
          </Mini>
        </div>
      )}
      {modal === 'model' && <WorkspaceModel workspace={workspace} close={() => setModal('')}
        apply={info => setParser({ available: true, mode: 'configured', model: info.model })} />}
      {modal === 'parse' && <ParseDialog workspace={workspace} definition={def} mode={parser.mode} model={parser.model} adopt={adoptParsed} close={() => setModal('')} />}
      {modal === 'apps' && <WorkspaceApps close={() => setModal('')} />}
      {modal === 'releases' && (
        <ReleaseDialog definition={def} compiled={compiled} close={() => setModal('')} />
      )}
      {modal === 'history' && (
        <TrialHistory appId={original.application.id} title={original.application.title} preferredNode={choice.type === 'node' ? [flow, choice.id] : null}
          onReuse={reuseTrialInputs} close={() => setModal('')} />
      )}
      {modal === 'plugins' && (
        <WorkspacePlugins
          def={def}
          catalog={catalog}
          refresh={refreshCatalog}
          refreshing={refreshing}
          update={acceptCatalog}
          close={() => setModal('')}
        />
      )}
      {(modal === 'start' || modal === 'existing') && (genericTrials ? (
        <GenericTrialDialog key={modal} title={original.application.title || original.application.id} apiBase="/api"
          close={() => setModal('')} savedRun={modal === 'existing' ? run : null}
          compiled={submitted.current?.compiled} definition={submitted.current?.definition}
          initialInputs={modal === 'start' ? submitted.current?.initialInputs : null} onRun={remember} />
      ) : (
        <RunDialog
          key={modal}
          close={() => setModal('')}
          existing={modal === 'existing'}
          savedRun={run}
          compiled={submitted.current?.compiled}
          initialInputs={modal === 'start' ? submitted.current?.initialInputs : null}
          definition={submitted.current?.definition}
          onRun={remember}
          resources={resources}
          workspace={workspace}
          refresh={refreshCatalog}
          refreshing={refreshing}
        />
      ))}
    </div>
  );
}

function App() {
  const app = new URLSearchParams(window.location.search).get('app');
  const apiBase = app ? '/api/applications/' + encodeURIComponent(app) : '/api';
  const [initial, setInitial] = useState(null),
    [error, setError] = useState('');
  useEffect(() => {
    api(apiBase + '/workflow')
      .then(setInitial)
      .catch((e) => setError(e.message));
  }, [apiBase]);
  if (initial && app && !initial.builtin) return <TextWorkbench initial={initial} apiBase={apiBase}/>;
  return initial ? (
    <Workbench original={initial.definition} initialCatalog={initial.catalog} parser={initial.parser}
      genericTrials={initial.generic_trials} />
  ) : (
    <div className="boot" role="status">
      {error || '正在打开工作流画布…'}
    </div>
  );
}
createRoot(document.getElementById('root')).render(<App />);
