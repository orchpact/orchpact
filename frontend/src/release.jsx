import { useEffect, useRef, useState } from 'react';
import { createRoot } from 'react-dom/client';
import {
  ArrowRight, Check, CheckCheck, CircleAlert, FilePlus2, FileText, FileType2,
  LoaderCircle, MessageSquareText, RotateCcw,
} from 'lucide-react';
import { Act, api } from './shared.jsx';
import { sendCommand, sendStart } from './commandKey.mjs';
import Candidate from './Candidate.jsx';
import WorkflowPublic from './WorkflowPublic.jsx';
import './release.css';

const appPath = window.location.pathname.replace(/\/$/, '');
const endpoint = '/api' + appPath;
const initialRun = new URLSearchParams(window.location.search).get('run');
const formatNames = { text: '纯文本', docx: 'Word 文档' };
const request = (path, body) => api(endpoint + path, body, 'app');
const runPath = (id) => '/runs/' + encodeURIComponent(id);

function Shell({ release, children }) {
  return (
    <>
      <header className="masthead"><div className="frame">
        <picture>
          <source media="(prefers-color-scheme: dark)" srcSet="/assets/logo-dark.svg" />
          <img src="/assets/logo.svg" alt="Orchpact · 序契" width="130" height="33" />
        </picture>
        {release && <span className="version">发布版本 <b>v{release.version}</b></span>}
      </div></header>
      <main className="frame">{children}</main>
    </>
  );
}

function Title({ detail }) {
  return <div className="title"><h1>报告助手</h1><p>{detail}</p></div>;
}

function ErrorMessage({ message }) {
  return message && <p className="error" role="alert"><CircleAlert size={18} />{message}</p>;
}

function FormatPicker({ formats, format, setFormat, disabled }) {
  const selected = formats.find((f) => f.value === format);
  return (
    <aside className="format-card">
      <div className="stationery" aria-hidden="true">
        <i className="sheet-back" />
        <i className="sheet-front"><i className="sheet-rule" /><i className="sheet-lines" /></i>
      </div>
      <fieldset disabled={disabled}>
        <legend>交付格式</legend>
        {formats.map(({ value }) => {
          const Icon = value === 'text' ? FileText : FileType2;
          return <label key={value} className={'format-option' + (format === value ? ' selected' : '')}>
            <input type="radio" name="format" value={value} checked={format === value}
              onChange={() => setFormat(value)} />
            <Icon size={19} aria-hidden="true" />
            <span>{formatNames[value] || value}</span>
            <i className="choice-mark" aria-hidden="true">{format === value && <Check size={12} />}</i>
          </label>;
        })}
      </fieldset>
      {selected && !selected.available && (
        <p className="format-warning" role="alert">
          <CircleAlert size={16} />
          {selected.missing?.length
            ? '此格式缺少工作空间绑定（' + selected.missing.join('、') + '）。请选择其他格式，或联系应用管理员。'
            : '此格式暂不可用。请选择其他格式，或联系应用管理员。'}
        </p>
      )}
    </aside>
  );
}

function Application() {
  const [release, setRelease] = useState(null);
  const [view, setView] = useState(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState('');
  const [format, setFormat] = useState('');
  const [topic, setTopic] = useState('');
  const [material, setMaterial] = useState('');
  const [note, setNote] = useState('');
  const [pending, setPending] = useState(false);
  const [error, setError] = useState('');
  const [failedStart, setFailedStart] = useState(null);
  const [needsReload, setNeedsReload] = useState(false);
  const busy = useRef(false);
  const chosen = release?.formats.find((f) => f.value === format);

  useEffect(() => {
    let active = true;
    async function open() {
      try {
        const releaseInfo = await request('');
        if (!active) return;
        setRelease(releaseInfo);
        setFormat(releaseInfo.default_format);
        if (initialRun !== null) {
          if (!initialRun) throw new Error('稿件链接不完整。');
          const recovered = await request(runPath(initialRun));
          if (active) setView(recovered);
        }
      } catch (e) {
        if (active) setLoadError(e.details?.code === 'not_found'
          ? '此浏览器无法打开该版本或稿件。请核对链接。' : e.message);
      } finally {
        if (active) setLoading(false);
      }
    }
    open();
    return () => { active = false; };
  }, []);

  async function submit(kind, restart) {
    if (busy.current || needsReload) return;
    if (kind === 'start' && (!chosen?.available || !topic.trim() || !material.trim())) return;
    if (kind === 'revise' && !note.trim()) return;
    busy.current = true;
    setPending(true);
    setError('');
    setFailedStart(null);
    try {
      let next;
      if (kind === 'start') {
        next = await sendStart(endpoint + '/runs', { inputs: { topic, material, format } },
          body => request('/runs', body), restart);
        const url = new URL(window.location.href);
        url.searchParams.set('run', next.run_id);
        window.history.replaceState(null, '', url);
      } else {
        const body = { kind, binding: view.binding, fields: kind === 'revise' ? { note } : {} };
        const path = runPath(view.run_id) + (kind === 'confirm' ? '/confirm' : '/actions');
        next = await sendCommand(endpoint + path, body, data => request(path, data));
      }
      setView(next);
      setNote('');
      if (kind === 'start') window.scrollTo(0, 0);
    } catch (e) {
      if (kind === 'start' && e.details?.code === 'model_response_invalid') setFailedStart(e);
      if (e.details?.code === 'stale_binding' || e.details?.code === 'wait_closed') {
        // The reviewer must read the current candidate before sending a new action.
        setNeedsReload(true);
        setError('稿件已在其他页面更新。请重新打开当前稿件再审阅。');
      } else {
        setError(e.message);
        if (kind === 'start' && e.details?.code === 'binding_unavailable') {
          try { setRelease(await request('')); } catch { /* Keep the original actionable error. */ }
        }
      }
    } finally {
      busy.current = false;
      setPending(false);
    }
  }

  if (loading || loadError) return (
    <Shell release={release}>
      <Title detail={loading ? '正在打开…' : '无法打开此链接。'} />
      <ErrorMessage message={loadError} />
      {loadError && <div className="error-links"><a href={window.location.href}>重试</a>
        {release && initialRun !== null && <a href={appPath}>新建报告</a>}</div>}
    </Shell>
  );

  return (
    <Shell release={release}>
      <Title detail={view
        ? view.status === 'completed' ? '这份报告已确认，可下载交付文件。' : '阅读本版稿件，可以提交修改意见或确认交付。'
        : '填写主题和参考材料，选择格式生成初稿。'} />
      {!view ? (
        <form className="compose" onChange={() => { if (failedStart) { setFailedStart(null); setError(''); } }}
          onSubmit={(e) => { e.preventDefault(); submit('start'); }}>
          <div className="fields">
            <label>报告主题
              <input required value={topic} disabled={pending}
                placeholder="例如本月研发进展" onChange={(e) => setTopic(e.target.value)} />
            </label>
            <label>参考材料
              <textarea required rows={7} value={material} disabled={pending}
                placeholder="粘贴报告所依据的事实、数据或会议记录"
                onChange={(e) => setMaterial(e.target.value)} />
            </label>
          </div>
          <FormatPicker formats={release.formats} format={format} setFormat={setFormat} disabled={pending} />
          <div className="compose-action">
            <ErrorMessage message={error} />
            <Act type={failedStart ? 'button' : 'submit'} className="primary"
              onClick={failedStart ? () => submit('start', failedStart) : undefined}
              disabled={pending || !topic.trim() || !material.trim() || !chosen?.available}>
              {failedStart ? '重新生成（可能计费）' : '生成初稿'} {pending ? <LoaderCircle className="spin" size={16} /> : <ArrowRight size={16} />}
            </Act>
          </div>
        </form>
      ) : (
        <div className={'review-layout' + (view.status === 'completed' ? ' finished' : '')}>
          <article className="manuscript" aria-label="稿件预览"><Candidate view={view} /></article>
          <aside className="review-controls">
            {view.status === 'waiting' && <>
              <h2><MessageSquareText size={20} />稿件审阅</h2>
              <label>修改意见
                <textarea rows={4} value={note} disabled={pending || needsReload}
                  placeholder="指出要调整的段落或补充的信息" onChange={(e) => setNote(e.target.value)} />
              </label>
              <Act disabled={!note.trim() || pending || needsReload} onClick={() => submit('revise')}>
                <RotateCcw size={15} />提交修改
              </Act>
              <div className="confirm-action">
                <Act className="primary" disabled={pending || needsReload} onClick={() => submit('confirm')}>
                  <CheckCheck size={17} />确认交付
                </Act>
              </div>
            </>}
            <ErrorMessage message={error} />
            {needsReload && <a className="open-link" href={window.location.href}>重新打开当前稿件</a>}
            <a className="new-report" href={appPath}><FilePlus2 size={16} />新建报告</a>
          </aside>
        </div>
      )}
    </Shell>
  );
}

const generic = document.querySelector('meta[name="app-view"]')?.content === 'workflow';
createRoot(document.getElementById('root')).render(generic ? <WorkflowPublic endpoint={endpoint} /> : <Application />);
