import { useEffect, useState } from 'react';
import { Act, api } from './shared.jsx';
import WorkflowRun from './WorkflowRun.jsx';

function pageLink(params = {}) {
  const url = new URL(window.location.pathname, window.location.origin);
  for (const [key, value] of Object.entries(params)) {
    if (value) url.searchParams.set(key, value);
  }
  return url.pathname + url.search;
}

function Inbox({ endpoint, mine }) {
  const [rows, setRows] = useState(null);
  const [error, setError] = useState('');
  const [revision, setRevision] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    let timer;
    async function refresh() {
      try {
        const { items } = await api(endpoint + '/inbox', undefined, 'app', controller.signal);
        if (!controller.signal.aborted) { setRows(items); setError(''); }
      } catch (e) {
        if (!controller.signal.aborted) setError(e.message);
      } finally {
        if (!controller.signal.aborted) timer = setTimeout(refresh, 10000);
      }
    }
    refresh();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [endpoint, revision]);
  return <section className="workflow-inbox" aria-labelledby="inbox-title">
    <div className="inbox-heading"><h2 id="inbox-title">我的审核待办</h2>
      <Act onClick={() => setRevision(v => v + 1)}>刷新待办</Act></div>
    {error && <p role="alert">{error}</p>}
    {rows === null ? (!error && <p role="status">读取待办中…</p>) : rows.length ? <ul>
      {rows.map(({ run_id, binding, label, role }) =>
        <li key={binding.wait_id}><a href={pageLink({ inbox: '1', run: run_id, wait: binding.wait_id, mine })}>
          <strong>{label}</strong><span>{role} · 运行 {run_id.slice(0, 8)}</span>
        </a></li>)}
    </ul> : <p>当前没有待审核任务。</p>}
  </section>;
}

export default function WorkflowPublic({ endpoint }) {
  const [page, setPage] = useState(null);
  const [error, setError] = useState('');
  useEffect(() => {
    const controller = new AbortController();
    async function open() {
      const meta = await api(endpoint, undefined, 'app', controller.signal);
      const query = new URL(window.location.href).searchParams;
      const inbox = meta.uses_interactions && query.get('inbox') === '1';
      const runId = query.get('run');
      const identity = meta.uses_interactions ? await api(endpoint + '/me', undefined, 'app', controller.signal) : null;
      const requiresLink = identity?.identity_required === true && !identity.linked;
      let view = null, taskError = '';
      if (runId && !requiresLink) {
        try {
          view = await api(endpoint + '/runs/' + encodeURIComponent(runId), undefined, 'app', controller.signal);
          if (inbox && (!view.can_act || view.interaction?.actor !== 'reviewer' || view.binding?.wait_id !== query.get('wait'))) {
            taskError = '这项待办已更新，请返回待办重新打开。';
            view = null;
          }
        } catch (e) {
          if (!inbox) throw e;
          taskError = '无法打开这项任务，请返回待办查看当前分配。';
        }
      }
      if (!controller.signal.aborted) {
        document.title = meta.title + ' · Orchpact';
        setPage({ meta, view, identity, requiresLink, inbox, taskError, mine: inbox ? query.get('mine') : runId });
      }
    }
    open().catch(e => { if (!controller.signal.aborted) setError(e.message); });
    return () => controller.abort();
  }, [endpoint]);
  function remember(view) {
    if (view.status === 'submitted') {
      window.history.replaceState(null, '', pageLink({ inbox: '1', mine: page.mine }));
      setPage(previous => ({ ...previous, inbox: true, view: null, message: '审核操作已提交。' }));
    } else {
      window.history.replaceState(null, '', pageLink({ run: view.run_id }));
      setPage(previous => ({ ...previous, view, mine: view.run_id }));
    }
  }
  return <>
    <header className="masthead"><div className="frame">
      <picture><source media="(prefers-color-scheme: dark)" srcSet="/assets/logo-dark.svg"/>
        <img src="/assets/logo.svg" alt="Orchpact · 序契" width="130" height="33"/></picture>
      {page && <span className="version">发布版本 <b>v{page.meta.version}</b></span>}
    </div></header>
    <main className="frame workflow-public">
      {error ? <p role="alert">{error}</p> : !page ? <p role="status">读取应用中…</p> : <>
        <div className="title"><h1>{page.meta.title}</h1></div>
        {page.meta.uses_interactions && <>
          <nav aria-label="应用导航" className="workflow-nav">
            <a aria-current={!page.inbox ? 'page' : undefined} href={pageLink({ run: page.mine })}>我的运行</a>
            <a aria-current={page.inbox ? 'page' : undefined} href={pageLink({ inbox: '1', mine: page.mine })}>审核待办</a>
          </nav>
          {page.requiresLink ? <section className="workflow-link-account">
            <h2>登记使用身份</h2>
            <p>请将此浏览器标识交给工作空间管理员。管理员核实身份并绑定账号后，刷新即可使用应用。</p>
            <p>浏览器标识 <code>{page.identity.reader_id}</code></p>
            <Act onClick={() => window.location.reload()}>刷新身份</Act>
          </section> : <details className="workflow-identity"><summary>当前身份</summary>
            <p>{page.identity.linked ? '已登记账号' : '当前使用者'} <code>{page.identity.actor_id}</code></p>
            {page.identity.reader_id && <p>浏览器标识 <code>{page.identity.reader_id}</code></p>}
          </details>}
        </>}
        {page.message && <p role="status">{page.message}</p>}
        {page.taskError && <p role="alert">{page.taskError}</p>}
        {page.inbox && !page.view ? <Inbox endpoint={endpoint} mine={page.mine}/> :
          !page.requiresLink && <WorkflowRun endpoint={endpoint} tokenScope="app" inputs={page.meta.inputs} types={page.meta.types} labels={page.meta.input_labels}
            actions={page.meta.actions} initial={page.view} onRun={remember}/>}
        {!page.inbox && page.view && <a className="new-report" href={pageLink()}>开始新的运行</a>}
      </>}
    </main>
  </>;
}
