import { useEffect, useRef, useState } from 'react';
import { ArrowUpRight, PackageCheck, Upload, X } from 'lucide-react';
import { Act, Mini, api } from './shared.jsx';

export default function ReleaseDialog({ definition, compiled, appId = definition?.application.id, trial, close, apiBase = '/api' }) {
  const dialog = useRef(null);
  const inFlight = useRef(false);
  const [releases, setReleases] = useState([]);
  const [loading, setLoading] = useState(true);
  const [publishing, setPublishing] = useState(false);
  const [error, setError] = useState('');
  const [justPublished, setJustPublished] = useState(null);
  const digest = trial ? trial.program_sha256 : compiled?.program_sha256;
  const current = releases.find((release) => release.program_sha256 === digest);
  const visibleReleases = trial ? releases.filter((release) => release === current) : releases;

  useEffect(() => {
    const el = dialog.current;
    const opener = document.activeElement;
    let active = true;
    el.showModal();
    api(apiBase + '/releases')
      .then(({ releases }) => {
        if (active) setReleases(releases.filter((release) => release.app_id === appId));
      })
      .catch((e) => { if (active) setError(e.message); })
      .finally(() => { if (active) setLoading(false); });
    return () => {
      active = false;
      el.close();
      opener?.focus?.();
    };
  }, [appId, apiBase]);

  async function publish() {
    if (!digest || loading || inFlight.current || current) return;
    inFlight.current = true;
    setPublishing(true);
    setError('');
    try {
      const release = trial
        ? await api(apiBase + '/trials/' + encodeURIComponent(trial.run_id) + '/publish', { program_sha256: digest, confirmed: true })
        : await api(apiBase + '/releases', { definition, program_sha256: digest });
      if (release.app_id !== appId || release.program_sha256 !== digest)
        throw new Error('发布回执与所选工作流快照不一致。请重新打开发布面板核对版本。');
      setReleases((previous) => [release, ...previous.filter((item) => item.version !== release.version)]);
      setJustPublished(release.version);
    } catch (e) {
      setError(e.message);
    } finally {
      inFlight.current = false;
      setPublishing(false);
    }
  }

  return (
    <dialog
      ref={dialog}
      className="run-dialog release-dialog"
      aria-labelledby="release-title"
      onCancel={(e) => { e.preventDefault(); if (!inFlight.current) close(); }}
    >
      <header>
        <span className="run-header-icon"><PackageCheck size={19} /></span>
        <div>
          <span className="micro">{appId}</span>
          <h2 id="release-title">{trial ? '发布试运行快照' : '应用发布'}</h2>
        </div>
        <Mini label="关闭发布面板" onClick={close} disabled={publishing}><X size={16} /></Mini>
      </header>
      <div className="dialog-content">
        <div className={'release-current' + (trial ? ' release-trial' : '')}>
          <div>
            <h3>{trial ? trial.side + '试运行' : '当前画布'}</h3>
            {trial && <>
              <dl className="release-trial-ids">
                <dt>运行编号</dt><dd><code>{trial.run_id}</code></dd>
                <dt>工作流快照</dt><dd><code>{digest}</code></dd>
              </dl>
              {!current && <p>确认后，用户打开应用时将运行这次试运行使用的完整工作流。</p>}
            </>}
            {current ? <p role="status">已发布为 v{current.version}</p> : !trial && (compiled
              ? <p>编译通过 · <code>{digest.slice(0, 8)}</code></p>
              : <p>请先编译校验当前定义。</p>)}
          </div>
          <div className="release-actions">
            {trial && <Act onClick={close} disabled={publishing}>返回对比</Act>}
            <Act className="primary" onClick={publish} disabled={!digest || loading || publishing || !!current}>
              <Upload size={15} />{publishing ? '发布中…' : trial ? '确认发布此快照' : '发布当前版本'}
            </Act>
          </div>
        </div>
        {error && <p className="inline-error" role="alert">{error}</p>}
        {(!trial || current) && <h3 className="release-history-heading">{trial ? '此快照的应用' : '已发布版本'}</h3>}
        {loading ? <p className="hint" role="status">正在读取版本…</p> : visibleReleases.length ? (
          <ul className="release-list">
            {[...visibleReleases].sort((a, b) => b.version - a.version).map((release) => (
              <li key={release.version}>
                <a href={release.url} target="_blank" rel="noopener" aria-label={'打开应用 v' + release.version}>
                  <strong>v{release.version}</strong>
                  <code title={release.program_sha256}>{release.program_sha256.slice(0, 8)}</code>
                  <span>打开应用 <ArrowUpRight size={14} /></span>
                </a>
              </li>
            ))}
          </ul>
        ) : !trial && !error && <p className="hint">首个版本发布后，这里会显示用户可以直接打开的应用链接。</p>}
        <span className="release-announcement" role="status">
          {justPublished && '应用 v' + justPublished + ' 已发布'}
        </span>
      </div>
    </dialog>
  );
}
