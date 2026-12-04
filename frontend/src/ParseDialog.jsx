import { useEffect, useRef, useState } from 'react';
import { ArrowRight, Check, CircleAlert, LoaderCircle, TextCursorInput, X } from 'lucide-react';
import { sendCommand } from './commandKey.mjs';
import { canDrawDraft } from './graph.mjs';
import { Act, Mini, api } from './shared.jsx';

const examples = [
  ['提纲写作', '先列提纲，再按提纲写报告'],
  ['纯文本审核', '根据主题和材料写报告，只交付纯文本。用户预览后可以要求修改，确认后交付。'],
  ['Word 标题接线', '生成文本或 Word 报告，Word 标题使用报告主题。'],
];

function changes(before, after, path = '') {
  if (Object.is(before, after)) return [];
  if (before && after && typeof before === 'object' && typeof after === 'object'
      && !Array.isArray(before) && !Array.isArray(after)) {
    return [...new Set([...Object.keys(before), ...Object.keys(after)])].flatMap((key) =>
      changes(before[key], after[key], path ? path + '.' + key : key));
  }
  if (Array.isArray(before) && Array.isArray(after) && JSON.stringify(before) === JSON.stringify(after)) return [];
  return [{ path, before, after }];
}

function valueLabel(value) {
  if (value === undefined) return '无';
  if (typeof value === 'string') return value;
  return JSON.stringify(value);
}

export function diagnosticPlace(issue) {
  if (issue.source_path) return issue.source_path;
  const edge = issue.edge;
  if (edge) {
    const port = edge.port ? '.args.' + edge.port : '';
    return [edge.workflow, edge.node, edge.branch == null ? 'next' : 'cases.' + edge.branch]
      .filter(Boolean).join('.') + port;
  }
  return [issue.workflow, issue.node, issue.field].filter(Boolean).join('.');
}

export default function ParseDialog({ workspace, definition, mode, model, adopt, close }) {
  const dialog = useRef(null);
  const [description, setDescription] = useState('');
  const [result, setResult] = useState(null);
  const [working, setWorking] = useState(false);
  const [error, setError] = useState('');
  const pending = useRef(false);

  useEffect(() => {
    const el = dialog.current, opener = document.activeElement;
    el.showModal();
    return () => { el.close(); opener?.focus?.(); };
  }, []);

  function edit(text) {
    setDescription(text);
    setResult(null);
    setError('');
  }

  async function parse(event) {
    event.preventDefault();
    if (!description.trim() || pending.current) return;
    pending.current = true;
    setWorking(true);
    setResult(null);
    setError('');
    try {
      const parsed = await sendCommand(workspace + '/parse', { description: description.trim(), definition },
        body => api('/api/parse', body));
      if (parsed.definition && !canDrawDraft(parsed.definition, definition)) {
        setResult({ definition: null, diagnostics: [...parsed.diagnostics, { message: '生成的结构无法显示在画布上。' }] });
      } else setResult(parsed);
    } catch (e) {
      setError(e.message);
    } finally {
      pending.current = false;
      setWorking(false);
    }
  }

  const candidate = result?.definition;
  const edits = candidate ? changes(definition, candidate) : [];
  const issues = result?.diagnostics || [];
  return (
    <dialog ref={dialog} className="run-dialog parse-dialog" aria-labelledby="parse-title"
      onCancel={(e) => { e.preventDefault(); if (!working) close(); }}>
      <header>
        <span className="run-header-icon"><TextCursorInput size={19} /></span>
        <div><span className="micro">{mode === 'offline' ? '离线文本模型' : (model || '工作空间文本模型')}</span><h2 id="parse-title">描述流程</h2></div>
        <Mini label="关闭流程解析" disabled={working} onClick={close}><X size={16} /></Mini>
      </header>
      <div className="dialog-content">
        <form onSubmit={parse}>
          {mode === 'offline' && <p className="parse-scope">离线示例支持提纲写作、文本和 Word 交付分支，以及 Word 标题的来源。</p>}
          <label className="field">
            <span>流程描述</span>
            <textarea required autoFocus disabled={working} rows={4} value={description}
              placeholder="写下需要的步骤、输入和交付方式"
              onChange={(e) => edit(e.target.value)} />
          </label>
          <div className="parse-tools">
            <div aria-label="描述示例" className="parse-examples">
              {examples.map(([label, text]) => (
                <button type="button" disabled={working} key={label} onClick={() => edit(text)}>{label}</button>
              ))}
            </div>
            <Act type="submit" disabled={working || !description.trim()} className={candidate ? '' : 'primary'}>
              {working ? <LoaderCircle size={14} className="spin" /> : <TextCursorInput size={14} />}
              {working ? '解析中…' : '生成草稿'}
            </Act>
          </div>
        </form>
        {error && <p className="inline-error" role="alert">{error}</p>}
        {result && (
          <section className="parse-result" aria-label="解析结果">
            <h3>{issues.length ? <CircleAlert size={16} /> : <Check size={16} />}
              {issues.length ? '草稿需要修正' : '草稿已通过编译'}</h3>
            {issues.map((issue, i) => <div className="parse-issue" key={i} role="alert">
              <p>{issue.message}</p><code>{diagnosticPlace(issue)}</code>
            </div>)}
            {candidate ? <>
              <p className="hint">{edits.length ? '与当前画布相比，' + edits.length + ' 处定义将变更。'
                : '生成结果与当前画布一致。'}</p>
              {edits.length > 0 && <ul className="parse-diff">
                {edits.slice(0, 6).map(({path, before, after}) => <li key={path}>
                  <code>{path}</code>
                  <span><del>{valueLabel(before)}</del><ArrowRight size={12} /><ins>{valueLabel(after)}</ins></span>
                </li>)}
              </ul>}
              <details><summary>查看完整工作流定义</summary>
                <pre tabIndex={0}>{JSON.stringify(candidate, null, 2)}</pre>
              </details>
              <div className="run-actions">
                <Act onClick={close}>保留当前草稿</Act>
                <Act className="primary" onClick={() => adopt(result)}>载入画布 <ArrowRight size={14} /></Act>
              </div>
            </> : <p className="hint">请调整描述后重新生成。当前画布已保留。</p>}
          </section>
        )}
      </div>
    </dialog>
  );
}
