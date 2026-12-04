import { useEffect, useRef, useState } from 'react';
import { Check, CircleAlert, Cpu, LoaderCircle, X } from 'lucide-react';
import { Act, Mini, api } from './shared.jsx';

export default function WorkspaceModel({ workspace, apply, close }) {
  const dialog = useRef(null);
  const [saved, setSaved] = useState(null);
  const [endpoint, setEndpoint] = useState('');
  const [model, setModel] = useState('');
  const [key, setKey] = useState('');
  const [removeKey, setRemoveKey] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [confirmed, setConfirmed] = useState(false);

  useEffect(() => {
    let active = true;
    const el = dialog.current, opener = document.activeElement;
    el.showModal();
    api('/api/model').then(info => {
      if (!active) return;
      if (info.workspace_id !== workspace) throw new Error('工作空间已切换，请重新打开画布。');
      setSaved(info);
      setEndpoint(info.endpoint || '');
      setModel(info.model || '');
    }).catch(e => { if (active) setError(e.message); });
    return () => { active = false; el.close(); opener?.focus?.(); };
  }, [workspace]);

  const retainKey = saved?.has_api_key && endpoint.trim() === saved.endpoint;
  async function save(event) {
    event.preventDefault();
    if (!saved || busy) return;
    setBusy(true);
    setError('');
    setConfirmed(false);
    try {
      const data = { endpoint: endpoint.trim(), model: model.trim() };
      if (removeKey || (!key && !retainKey)) data.api_key = '';
      else if (key) data.api_key = key;
      const info = await api('/api/model', data);
      if (info.workspace_id !== workspace) throw new Error('工作空间已切换，请重新打开画布。');
      setSaved(info);
      setEndpoint(info.endpoint);
      setModel(info.model);
      setKey('');
      setRemoveKey(false);
      setConfirmed(true);
      apply(info);
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <dialog ref={dialog} className="run-dialog model-dialog" aria-labelledby="workspace-model-title"
      onCancel={e => { e.preventDefault(); if (!busy) close(); }}>
      <header>
        <span className="run-header-icon"><Cpu size={19} /></span>
        <div><span className="micro">{workspace}</span><h2 id="workspace-model-title">工作空间文本模型</h2></div>
        <Mini label="关闭模型设置" disabled={busy} onClick={close}><X size={17} /></Mini>
      </header>
      <div className="dialog-content">
        {saved ? (
          <form onSubmit={save} onChange={() => { setConfirmed(false); setError(''); }}>
            <p className="model-scope">流程解析、提纲、出稿和修订共用这份配置。已开始的报告沿用启动时的模型版本。</p>
            <label className="field">模型服务地址
              <input required type="url" autoComplete="off" spellCheck={false} value={endpoint}
                disabled={busy} placeholder="http://127.0.0.1:8000/v1/chat/completions"
                onChange={e => { setEndpoint(e.target.value); setRemoveKey(false); }} />
            </label>
            <label className="field">模型名称
              <input required autoComplete="off" spellCheck={false} value={model} disabled={busy}
                placeholder="模型服务提供的名称" onChange={e => setModel(e.target.value)} />
            </label>
            <label className="field">API 密钥
              <input type="password" autoComplete="new-password" spellCheck={false} value={key}
                disabled={busy || removeKey} onChange={e => setKey(e.target.value)}
                placeholder={retainKey && !removeKey ? '已保存，留空即可沿用' : '按需填写'} />
            </label>
            {retainKey && <label className="model-key-option">
              <input type="checkbox" checked={removeKey} disabled={busy}
                onChange={e => { setRemoveKey(e.target.checked); setKey(''); }} />移除已保存的密钥
            </label>}
            {saved.has_api_key && !retainKey && <p className="hint">新地址需单独填写所用密钥。</p>}
            <div className="model-actions">
              <div role="status">{confirmed
                ? <><Check size={15} />已保存模型配置</>
                : saved.configured ? <>当前模型 <code>{saved.model}</code></> : '当前使用离线示例'}</div>
              <Act className="primary" type="submit" disabled={busy || !endpoint.trim() || !model.trim()}>
                {busy && <LoaderCircle className="spin" size={15} />}保存配置
              </Act>
            </div>
          </form>
        ) : !error && <p className="hint" role="status">正在读取模型配置…</p>}
        {error && <p className="inline-error" role="alert"><CircleAlert size={15} />{error}</p>}
      </div>
    </dialog>
  );
}
