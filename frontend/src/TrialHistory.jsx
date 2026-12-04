import { useEffect, useRef, useState } from 'react';
import { History, PackageCheck, RotateCcw, X } from 'lucide-react';
import { Act, Mini, SelectField, api, flowLabel, nodeNames } from './shared.jsx';
import ReleaseDialog from './ReleaseDialog.jsx';
import TrialExport from './TrialExport.jsx';

const trialPath = id => '/api/trials/' + encodeURIComponent(id);
const nodeKey = ({ workflow, node }) => JSON.stringify([workflow, node]);
const emptyNodes = [];
const sides = ['前一次', '后一次'];

function useRecord(path, runId) {
  const [record, setRecord] = useState(null);
  useEffect(() => {
    if (!path) return;
    const controller = new AbortController();
    api(path, undefined, 'canvas', controller.signal)
      .then(data => {
        if (data.run_id !== runId) throw new Error('返回的记录与所选试运行不符。');
        if (!controller.signal.aborted) setRecord({ path, data });
      })
      .catch(error => {
        if (!controller.signal.aborted) setRecord({ path, error: error.message });
      });
    return () => controller.abort();
  }, [path, runId]);
  return path && record?.path === path ? record : { loading: Boolean(path) };
}

function useNodeCall(runId, nodes, pair) {
  const present = pair && nodes.some(item => item.workflow === pair[0] && item.node === pair[1]);
  const tracePath = present && runId
    ? '/api/runs/' + encodeURIComponent(runId) + '/trace/' + pair.map(encodeURIComponent).join('/') : null;
  const record = useRecord(tracePath, runId);
  const [picked, setPicked] = useState(null);
  const trace = record.data;
  const matches = trace && trace.workflow === pair[0] && trace.node === pair[1];
  const calls = matches ? trace.calls : [];
  const call = (picked?.path === tracePath && calls.find(c => c.sequence === picked.sequence)) || calls.at(-1);
  return {
    calls, call, loading: record.loading,
    error: record.error || (trace && !matches ? '返回的记录与所选节点不符。' : ''),
    pick: sequence => setPicked({ path: tracePath, sequence }),
    missing: Boolean(runId && pair && !present),
  };
}

const statusNames = { waiting: '待审阅', completed: '已完成', failed: '失败', running: '未完成' };
function runName(run) {
  const time = run.started_at ? new Date(run.started_at).toLocaleString('zh-CN', { hour12: false }) : '时间未记录';
  return time + ' · ' + run.run_id.slice(0, 8);
}

function RunColumn({ side, run, runs, select, reuse, selectForRelease, busy, record, trace, nodeKeySelected }) {
  const name = sides[side];
  const options = (!run && runs.length === 1 ? [] : runs).map(item => ({ value: item.run_id, label: runName(item) }));
  if (!run) options.unshift({ value: '', label: '选择另一条试运行记录' });
  return <div className="trial-column" data-testid={'compare-' + (side ? 'after' : 'before')}>
    <SelectField label={name + '试运行'} value={run?.run_id || ''} options={options} onChange={select} />
    {run && <>
      <div className="trial-meta">
        <span>{statusNames[run.status] || run.status}</span>
        <code title={run.program_sha256}>快照 {run.program_sha256.slice(0, 8)}</code>
        <button type="button" className="trial-reuse" disabled={busy} onClick={() => reuse(run.run_id)}>
          <RotateCcw size={12} />复用这次输入
        </button>
      </div>
      {['waiting', 'completed'].includes(run.status) && (
        <Act className="trial-select-release" disabled={busy}
          onClick={() => selectForRelease({ run_id: run.run_id, program_sha256: run.program_sha256, side: name })}>
          <PackageCheck size={14} />选择这次发布
        </Act>
      )}
      <TrialExport key={run.run_id} trial={run}/>
      {record.error || trace.error ? <p role="alert" className="inline-error">{record.error || trace.error}</p>
        : record.loading || trace.loading ? <p className="hint" role="status">读取记录中…</p>
        : trace.missing ? <p className="hint">此快照中没有所选节点。</p>
        : nodeKeySelected && !trace.call ? <p className="hint">本次试运行未记录这个节点的调用。</p>
        : null}
      {trace.calls.length > 1 && <SelectField label={name + '调用轮次'} value={String(trace.call.sequence)}
        options={trace.calls.map((item, i) => ({ value: String(item.sequence), label: '第 ' + (i + 1) + ' 次 · 调用序号 ' + item.sequence }))}
        onChange={value => trace.pick(Number(value))} />}
      {trace.call && <p className="trial-call-meta">{trace.call.source === 'offline' ? '离线模型' : '工作空间模型'} · 调用序号 {trace.call.sequence}</p>}
      {trace.call?.status === 'invalid' && <p role="alert" className="inline-error">{trace.call.error || '模型返回未通过输出校验。'}</p>}
    </>}
  </div>;
}

const fields = [
  ['prompt', '完整提示词'],
  ['inputs', '节点输入'],
  ['output', '节点输出'],
  ['messages', '发送给模型的消息'],
  ['raw_response', '模型返回原文'],
];

function comparable(value) {
  if (Array.isArray(value)) return value.map(comparable);
  if (value && typeof value === 'object') {
    return Object.fromEntries(Object.keys(value).sort().map(key => [key, comparable(value[key])]));
  }
  return value;
}

function Comparison({ before, after, unavailable }) {
  if (!before && !after) return null;
  return <div className="trial-comparison">
    {fields.map(([key, title]) => {
      const a = before?.[key], b = after?.[key];
      const aligned = a != null && b != null;
      const same = aligned && JSON.stringify(comparable(a)) === JSON.stringify(comparable(b));
      return <section className="trial-field" key={key} aria-label={title}>
        <h3>{title}{aligned && <span className={same ? 'trial-same' : 'trial-changed'}>{same ? '相同' : '有差异'}</span>}</h3>
        <div className="trial-pair">{[a, b].map((value, side) =>
          <div className="trial-value" key={side}>
            <span className="trial-side">{sides[side]}</span>
            {value == null ? <p className="hint">{[before, after][side] ? '未记录' : unavailable[side]}</p>
              : <pre tabIndex={0} aria-label={sides[side] + title} data-testid={(side ? 'after-' : 'before-') + key}>
                {typeof value === 'string' ? value : JSON.stringify(value, null, 2)}
              </pre>}
          </div>
        )}</div>
      </section>;
    })}
  </div>;
}

export default function TrialHistory({ appId, title = '报告助手', preferredNode, onReuse, close }) {
  const dialog = useRef(null);
  const reuseRequest = useRef(null);
  const [page, setPage] = useState({ cursor: null });
  const [history, setHistory] = useState({ runs: [], next: null });
  const [ids, setIds] = useState(['', '']);
  const [chosenNode, setChosenNode] = useState('');
  const [reuseBusy, setReuseBusy] = useState(false);
  const [reuseError, setReuseError] = useState('');
  const [releaseTrial, setReleaseTrial] = useState(null);
  const { runs, next } = history;
  const loading = history.page !== page;

  useEffect(() => {
    const el = dialog.current;
    const opener = document.activeElement;
    el.showModal();
    return () => {
      reuseRequest.current?.abort();
      el.close();
      opener?.focus?.();
    };
  }, []);
  useEffect(() => {
    const controller = new AbortController();
    const path = '/api/trials' + (page.cursor ? '?cursor=' + encodeURIComponent(page.cursor) : '');
    api(path, undefined, 'canvas', controller.signal)
      .then(({ runs: rows, next_cursor }) => {
        if (controller.signal.aborted) return;
        setHistory(old => ({ runs: page.cursor ? old.runs.concat(rows) : rows, next: next_cursor, page }));
        if (!page.cursor && rows.length)
          setIds(rows.length > 1 ? [rows[1].run_id, rows[0].run_id] : [rows[0].run_id, '']);
      })
      .catch(error => {
        if (!controller.signal.aborted) setHistory(old => ({ ...old, page, error: error.message }));
      });
    return () => controller.abort();
  }, [page]);

  const beforeNodes = useRecord(ids[0] && trialPath(ids[0]) + '/nodes', ids[0]);
  const afterNodes = useRecord(ids[1] && trialPath(ids[1]) + '/nodes', ids[1]);
  const first = beforeNodes.data?.nodes || emptyNodes, second = afterNodes.data?.nodes || emptyNodes;
  const nodes = new Map([...first, ...second].map(item => [nodeKey(item), item]));
  const node = [chosenNode, JSON.stringify(preferredNode),
    [...nodes].find(([, item]) => item.node === 'compose')?.[0], nodes.keys().next().value].find(key => nodes.has(key));
  const pair = node && !beforeNodes.loading && !afterNodes.loading ? JSON.parse(node) : null;
  const before = useNodeCall(ids[0], first, pair), after = useNodeCall(ids[1], second, pair);
  const unavailable = [beforeNodes, afterNodes].map((record, side) => {
    const trace = side ? after : before;
    if (!ids[side]) return '尚未选择试运行';
    if (record.loading || trace.loading) return '读取记录中…';
    if (record.error || trace.error) return '记录读取失败';
    return trace.missing ? '快照中无此节点' : '无调用记录';
  });

  function selectRun(side, id) {
    reuseRequest.current?.abort();
    setReuseBusy(false);
    setReuseError('');
    setIds(old => {
      if (id === old[1 - side]) return [old[1], old[0]];
      return side ? [old[0], id] : [id, old[1]];
    });
  }
  async function reuse(id) {
    reuseRequest.current?.abort();
    const controller = new AbortController();
    reuseRequest.current = controller;
    setReuseBusy(true);
    setReuseError('');
    try {
      const data = await api(trialPath(id) + '/inputs', undefined, 'canvas', controller.signal);
      if (data.run_id !== id) throw new Error('返回的输入与所选试运行不符。');
      if (!controller.signal.aborted) onReuse(data.inputs);
    } catch (error) {
      if (!controller.signal.aborted) setReuseError(error.message);
    } finally {
      if (!controller.signal.aborted) setReuseBusy(false);
    }
  }
  return <><dialog ref={dialog} className="run-dialog trial-history" aria-labelledby="trial-history-title"
    onCancel={e => { e.preventDefault(); close(); }}>
    <header>
      <span className="run-header-icon"><History size={19} /></span>
      <div><span className="micro">{title}</span><h2 id="trial-history-title">试运行历史</h2></div>
      <Mini label="关闭试运行历史" onClick={close}><X size={16} /></Mini>
    </header>
    <div className="dialog-content">
      {history.error && <p className="inline-error" role="alert">{history.error}
        <button type="button" onClick={() => setPage({ cursor: page.cursor })}>重试</button></p>}
      {!runs.length && (loading ? <p className="hint" role="status">正在读取试运行…</p>
        : !history.error && <p className="hint">暂无试运行记录。编译画布并运行一次即可在此查看。</p>)}
      {runs.length > 0 && <>
        <div className="trial-pair trial-controls">
          {[before, after].map((trace, side) => <RunColumn key={side} side={side}
            run={runs.find(item => item.run_id === ids[side])} runs={runs} select={id => selectRun(side, id)}
            reuse={reuse} selectForRelease={setReleaseTrial} busy={reuseBusy} record={side ? afterNodes : beforeNodes}
            trace={trace} nodeKeySelected={pair} />)}
        </div>
        {next && <Act className="trial-more" disabled={loading} onClick={() => setPage({ cursor: next })}>
          {loading ? '读取中…' : '加载更早的试运行'}
        </Act>}
        {reuseError && <p role="alert" className="inline-error">{reuseError}</p>}
        {runs.length === 1 && <p className="hint">再次试运行后，可在此对照两次模型调用。</p>}
        {node ? <>
          <div className="trial-node"><SelectField label="对比节点" value={node}
            options={[...nodes].map(([value, item]) => ({ value, label: flowLabel(item.workflow) + ' / ' + (nodeNames[item.node] || item.node) }))}
            onChange={setChosenNode} /></div>
          <Comparison before={before.call} after={after.call} unavailable={unavailable} />
        </> : !beforeNodes.loading && !afterNodes.loading && !beforeNodes.error && !afterNodes.error &&
          <p className="hint">所选快照中没有文本模型节点。</p>}
      </>}
    </div>
  </dialog>
    {releaseTrial && <ReleaseDialog appId={appId} trial={releaseTrial} close={() => setReleaseTrial(null)} />}
  </>;
}
