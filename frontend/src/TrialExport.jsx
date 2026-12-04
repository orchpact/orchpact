import { useEffect, useRef, useState } from 'react';
import { Download } from 'lucide-react';
import { Act, api, download } from './shared.jsx';

export default function TrialExport({ trial, apiBase = '/api' }) {
  const request = useRef(null);
  const [busy, setBusy] = useState(false), [error, setError] = useState(''), [saved, setSaved] = useState('');
  useEffect(() => () => request.current?.abort(), []);

  async function save() {
    if (request.current) return;
    const controller = new AbortController();
    request.current = controller;
    setError(''); setSaved(''); setBusy(true);
    try {
      const url = apiBase + '/trials/' + encodeURIComponent(trial.run_id) + '/export';
      const result = await api(url, undefined, 'canvas', controller.signal);
      if (controller.signal.aborted) return;
      if (result.run_id !== trial.run_id || result.program_sha256 !== trial.program_sha256 ||
          typeof result.document !== 'string' || !result.filename?.endsWith('.orchflow')) {
        throw new Error('导出回执与所选试运行快照不符。请重新选择记录。');
      }
      download(new Blob([result.document], { type: 'text/plain;charset=utf-8' }), result.filename);
      setSaved(result.filename);
    } catch (e) {
      if (!controller.signal.aborted) setError(e.message);
    } finally {
      request.current = null;
      if (!controller.signal.aborted) setBusy(false);
    }
  }

  return <div className="trial-export">
    <Act type="button" onClick={save} disabled={busy}><Download size={14}/>{busy ? '正在导出…' : '导出所选试运行'}</Act>
    {saved && <small role="status">已导出 {saved}</small>}
    {error && <p className="inline-error" role="alert">{error}</p>}
  </div>;
}
