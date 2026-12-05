import { useEffect, useRef, useState } from 'react';
import { ArrowUpRight, FileUp, Layers3, Plus, X } from 'lucide-react';
import { Act, Mini, api } from './shared.jsx';

export function Modal({ title, close, children, icon: Icon = Layers3 }) {
  const ref = useRef(null);
  useEffect(() => {
    const dialog = ref.current, opener = document.activeElement;
    dialog.showModal();
    return () => { dialog.close(); opener?.focus?.(); };
  }, []);
  return <dialog className="run-dialog text-modal" ref={ref} aria-label={title}
    onCancel={e => { e.preventDefault(); close(); }}>
    <header><span className="run-header-icon"><Icon size={18} /></span><h2>{title}</h2>
      <Mini label={'关闭' + title} onClick={close}><X size={17}/></Mini></header>
    <div className="dialog-content">{children}</div>
  </dialog>;
}

export function WorkspaceApps({ close }) {
  const [apps, setApps] = useState(null), [error, setError] = useState(''), [busy, setBusy] = useState(false);
  const [mode, setMode] = useState('blank');
  const sending = useRef(false);
  useEffect(() => {
    const abort = new AbortController();
    api('/api/applications', undefined, 'canvas', abort.signal).then(data => setApps(data.applications))
      .catch(e => { if (!abort.signal.aborted) setError(e.message); });
    return () => abort.abort();
  }, []);
  async function create(event) {
    event.preventDefault();
    if (sending.current) return;
    const form = new FormData(event.currentTarget);
    sending.current = true; setBusy(true); setError('');
    try {
      let path = '/api/applications', data = Object.fromEntries(form);
      if (mode === 'import') {
        const file = form.get('file');
        if (!file?.name.toLowerCase().endsWith('.orchflow')) throw new Error('请选择 .orchflow 工作流文件。');
        if (file.size > 2 * 1024 * 1024) throw new Error('工作流文件大小上限为 2 MiB。');
        let document;
        const content = await file.arrayBuffer();
        try { document = new TextDecoder('utf-8', { fatal: true, ignoreBOM: true }).decode(content); }
        catch { throw new Error('工作流文件需要使用 UTF-8 编码。'); }
        path += '/import';
        data = { document, id: form.get('id') };
        if (form.get('title').trim()) data.title = form.get('title').trim();
      }
      const result = await api(path, data);
      // If the author keeps their unsaved canvas at the browser's navigation
      // prompt, the newly created draft remains reachable from this directory.
      setApps(old => [...(old || []).filter(app => app.id !== result.id), { id: result.id, title: result.title }]);
      window.location.assign('/?app=' + encodeURIComponent(result.id));
    } catch (e) { setError(e.message); }
    finally { sending.current = false; setBusy(false); }
  }
  const content = <>
    {apps && <ul className="app-directory">{apps.map(app => <li key={app.id}><a href={app.builtin ? '/' : '/?app=' + encodeURIComponent(app.id)}>
      <span><strong>{app.title}</strong><code>{app.id}</code></span><ArrowUpRight size={15}/></a></li>)}</ul>}
    {!apps && !error && <p role="status" className="hint">正在读取应用…</p>}
    <div className="workspace-create-mode" role="group" aria-label="创建方式">
      {[['blank', '从空白创建', Plus], ['import', '从文件导入', FileUp]].map(([value, label, Icon]) =>
        <button key={value} type="button" aria-pressed={mode === value} disabled={busy}
          onClick={() => { setMode(value); setError(''); }}><Icon size={14}/>{label}</button>)}
    </div>
    {mode === 'blank' ? <form key="blank" onSubmit={create} className="text-form">
      <label className="field">应用名称<input name="title" required maxLength={100} /></label>
      <label className="field">应用标识<input name="id" required pattern="[A-Za-z][A-Za-z0-9_\-]*" placeholder="my-text-app" /></label>
      <div className="form-columns">
        <label className="field">输入字段<input name="input_name" required pattern="[A-Za-z_][A-Za-z0-9_]*" defaultValue="text" /></label>
        <label className="field">输入名称<input name="input_label" required defaultValue="输入文本" /></label>
      </div>
      <Act type="submit" disabled={busy} className="primary"><Plus size={15}/>创建空白应用</Act>
    </form> : <form key="import" onSubmit={create} className="text-form">
      <label className="field">工作流文件<input type="file" name="file" accept=".orchflow" required /></label>
      <label className="field">新应用标识<input name="id" required pattern="[A-Za-z][A-Za-z0-9_\-]*" placeholder="my-workflow" /></label>
      <label className="field">新应用名称（可选）<input name="title" maxLength={100} placeholder="沿用文件中的名称" /></label>
      <Act type="submit" disabled={busy} className="primary"><FileUp size={15}/>{busy ? '正在导入…' : '导入为新应用'}</Act>
    </form>}
    {error && <p role="alert" className="inline-error">{error}</p>}
  </>;
  return close ? <Modal title="工作空间应用" close={() => { if (!sending.current) close(); }}>{content}</Modal>
    : <main className="workspace-home"><img src="/assets/logo.svg" width="132" alt="Orchpact"/><h1>工作空间应用</h1>{content}</main>;
}
