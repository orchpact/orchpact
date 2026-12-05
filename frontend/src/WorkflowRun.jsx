import { useEffect, useId, useRef, useState } from 'react';
import { ArrowDown, ArrowRight, ArrowUp, CircleAlert, LoaderCircle } from 'lucide-react';
import { Act, api } from './shared.jsx';
import { pendingStartKeys, sendCommand, sendStart } from './commandKey.mjs';
import { encodeFields, fieldSpec, fieldValue, fileListAccept, fileListError, maxFileBytes, reusableFields } from './workflowFields.mjs';
import WorkflowOutput from './WorkflowOutput.jsx';
import './workflow-run.css';

function FileField({ label, media, update }) {
  const id = useId();
  const hint = id + '-hint';
  return <div className="workflow-field">
    <label htmlFor={id}>{label}</label>
    <input id={id} type="file" aria-describedby={hint} accept={media} required onChange={e => {
      const input = e.currentTarget;
      const file = input.files[0];
      input.setCustomValidity(file && (!file.size || file.size > maxFileBytes)
        ? '请选择非空文件，大小最多 8 MiB。' : '');
      update(file ?? null);
    }} />
    <small id={hint}>{media} · 最多 8 MiB</small>
  </div>;
}

function OrderedFilesField({ label, media, files, update }) {
  const id = useId();
  const keys = useRef(new WeakMap());
  const [error, setError] = useState('');
  function move(index, step) {
    const next = [...files];
    [next[index], next[index + step]] = [next[index + step], next[index]];
    update(next);
  }
  return <div className="workflow-field">
    <label htmlFor={id}>{label}</label>
    <input id={id} type="file" multiple required accept={fileListAccept(media)}
      aria-describedby={id + '-hint'} aria-invalid={!!error} onChange={e => {
        const input = e.currentTarget;
        const selection = [...input.files].sort((a, b) => a.name.localeCompare(b.name, 'zh', { numeric: true }));
        selection.forEach((file, i) => keys.current.set(file, i));
        const message = selection.length ? fileListError(selection, media) : '';
        input.setCustomValidity(message);
        setError(message);
        update(selection);
      }}/>
    <small id={id + '-hint'}>{media.join('、')} · 单个最多 8 MiB，合计最多 20 MiB。可多选，并调整处理顺序。</small>
    {error && <small role="alert">{error}</small>}
    {!!files.length && !error && <ol className="workflow-files" aria-label="文件处理顺序">
      {files.map((file, index) => <li key={keys.current.get(file)}>
        <div><span>{file.name}</span>
          {files.length > 1 && <span className="workflow-file-actions">
            <Act type="button" disabled={!index} aria-label={'上移 ' + file.name} onClick={() => move(index, -1)}><ArrowUp size={16}/></Act>
            <Act type="button" disabled={index === files.length - 1} aria-label={'下移 ' + file.name} onClick={() => move(index, 1)}><ArrowDown size={16}/></Act>
          </span>}
        </div>
      </li>)}
    </ol>}
  </div>;
}

function ScalarField({ label, required, choices, value, update, widget }) {
  const id = useId();
  const Control = widget === 'line' ? 'input' : 'textarea';
  return <div className="workflow-field">
    <label htmlFor={id}>{label}</label>
    {choices ? <select id={id} value={value} onChange={e => update(e.target.value)}>
      {choices.map(choice => <option key={choice}>{choice}</option>)}
    </select> : <Control id={id} rows={widget === 'line' ? undefined : 4} value={value} required={required}
      onChange={e => {
        const input = e.currentTarget;
        input.setCustomValidity(required && input.value && !input.value.trim() ? '请输入非空文本。' : '');
        update(input.value);
      }} />}
  </div>;
}

function Fields({ specs, types = {}, labels = {}, widgets = {}, values, setValues }) {
  return Object.entries(specs).map(([name, declaration]) => {
    const spec = fieldSpec(declaration, types);
    const value = fieldValue(values, name, spec);
    const label = Object.hasOwn(labels, name) ? labels[name] : name;
    const update = next => setValues({ ...values, [name]: next });
    if (spec.list) return <fieldset key={name} className="workflow-record"><legend>{label}</legend>
      {(value || []).map((item, index) => <div key={index}>
        <Fields specs={{ item: spec.list }} types={types} labels={{ item: String(index + 1) }} values={{ item }}
          setValues={row => update(value.map((old, i) => i === index ? row.item : old))}/>
        <Act type="button" onClick={() => update(value.filter((_, i) => i !== index))}>移除第 {index + 1} 项</Act>
      </div>)}
      <Act type="button" disabled={value.length >= 128} onClick={() => update([...(value || []), types[spec.list]?.record ? {} : ''])}>添加一项</Act>
    </fieldset>;
    if (spec.record) {
      return <fieldset key={name} className="workflow-record"><legend>{label}</legend>
        <Fields specs={spec.record} types={types} values={value || {}} setValues={update} />
      </fieldset>;
    }
    if (spec.file_media) return <FileField key={name} label={label} media={spec.file_media} update={update} />;
    if (spec.files_media) return <OrderedFilesField key={name} label={label} media={spec.files_media}
      files={value || []} update={update} />;
    return <ScalarField key={name} label={label} required={declaration === 'NonemptyText'}
      choices={spec.enum} widget={widgets[name]} value={value} update={update} />;
  });
}

function CandidateSource({ value, filename }) {
  const [open, setOpen] = useState(false);
  return <details className="workflow-source" onToggle={e => setOpen(e.currentTarget.open)}>
    <summary>查看候选来源</summary>
    {open && <WorkflowOutput value={value} filename={filename}/>}
  </details>;
}

function WorkflowAction({ name, action, pending, invoke, onEdit }) {
  const [values, setValues] = useState({});
  const labels = Object.keys(action.fields).length === 1 ? { [Object.keys(action.fields)[0]]: action.label } : {};
  return <form onSubmit={e => {
    e.preventDefault();
    const fields = Object.fromEntries(Object.keys(action.fields).map(key => [key, fieldValue(values, key, {})]));
    invoke(name, action, fields);
  }}>
    <fieldset disabled={pending}>
      <Fields specs={action.fields} labels={labels} values={values} setValues={next => {
        setValues(next);
        onEdit();
      }} />
      <Act className="primary" type="submit" disabled={pending}>{action.label}</Act>
    </fieldset>
  </form>;
}

// Commands and their idempotency keys are scoped to the exact author app or public release.
export default function WorkflowRun({ endpoint, tokenScope, inputs, types = {}, labels, actions, presentation = {}, requirements = [], trial, initial, initialInputs, onRun, onBusy }) {
  const [values, setValues] = useState(() => reusableFields(inputs, types, initialInputs));
  const [view, setView] = useState(initial);
  const [error, setError] = useState('');
  const [pending, setPending] = useState(false);
  const [invalidStart, setInvalidStart] = useState(null);
  const [retryAction, setRetryAction] = useState(null);
  const flight = useRef(false);
  const edited = useRef(false);
  useEffect(() => {
    if (tokenScope !== 'canvas' || initial || initialInputs || !trial?.program_sha256) return;
    const keys = pendingStartKeys(endpoint + '/runs');
    if (!keys.length) return;
    const controller = new AbortController();
    api(endpoint + '/runs/failed-start-inputs', { program_sha256: trial.program_sha256, request_keys: keys }, tokenScope, controller.signal)
      .then(({ inputs: previous, request_key }) => {
        if (controller.signal.aborted || edited.current || !previous || !keys.includes(request_key)) return;
        setValues(reusableFields(inputs, types, previous));
        setInvalidStart({ details: { code: 'model_response_invalid' }, failedCommandKey: request_key });
        setError('已恢复上次运行的文本输入。文件需要重新选择。');
      }).catch(e => { if (!controller.signal.aborted && !edited.current) setError(e.message); });
    return () => controller.abort();
  }, [endpoint, tokenScope, initial, initialInputs, trial?.program_sha256, inputs, types]);
  async function submit(operation, isStart = false, actionAttempt = null) {
    if (flight.current) return;
    flight.current = true;
    setPending(true);
    onBusy?.(true);
    setError('');
    try {
      const response = await operation();
      setView(response);
      setInvalidStart(null);
      setRetryAction(null);
      onRun?.(response);
    } catch (e) {
      if (isStart && e.details?.code === 'model_response_invalid') setInvalidStart(e);
      if (actionAttempt && e.details?.failed_call_id) {
        setRetryAction({ ...actionAttempt, body: { ...actionAttempt.body, retry_failed: e.details.failed_call_id } });
      }
      setError(e.message);
    } finally {
      flight.current = false;
      setPending(false);
      onBusy?.(false);
    }
  }
  function start(e) {
    e.preventDefault();
    edited.current = true;
    const retry = invalidStart;
    setInvalidStart(null);
    const path = endpoint + '/runs';
    submit(async () => {
      const data = { ...trial, inputs: await encodeFields(inputs, types, values) };
      return sendStart(path, data, body => api(path, body, tokenScope), retry);
    }, true);
  }
  function act(name, action, fields) {
    const suffix = action.via.includes('explicit_confirmation') && !action.via.includes('form') ? '/confirm' : '/actions';
    const path = endpoint + '/runs/' + encodeURIComponent(view.run_id) + suffix;
    setRetryAction(null);
    sendAction({ path, label: action.label, body: { kind: name, fields, binding: view.binding } });
  }
  function sendAction(attempt) {
    submit(() => sendCommand(attempt.path, attempt.body, body => api(attempt.path, body, tokenScope)), false, attempt);
  }
  const blocked = requirements.find(part => Object.entries(part.inputs).every(([name, val]) =>
    fieldValue(values, name, fieldSpec(inputs[name], types)) === val))?.missing || [];
  const payload = view?.candidate?.payload ?? view?.result;
  const permitted = view?.can_act === false || !view?.binding ? [] :
    Object.entries(view.actions ?? actions ?? {}).filter(([name]) => !view.interaction || view.interaction.actions.includes(name));
  return <div className="workflow-run">
    {!view ? <form onSubmit={start} onChange={() => { edited.current = true; setInvalidStart(null); setError(''); }}>
      <fieldset disabled={pending}>
        <div className="workflow-start-fields" data-layout={presentation.layout || 'stack'}>
          <Fields specs={inputs} types={types} labels={labels} widgets={presentation.fields} values={values} setValues={setValues} />
        </div>
        {!!blocked.length && <p role="status" className="workflow-error">当前选项缺少资源绑定：{blocked.join('、')}</p>}
        <Act className="primary" type="submit" disabled={pending || !!blocked.length}>
          {pending ? <LoaderCircle className="spin" size={16}/> : <ArrowRight size={16}/>}
          {invalidStart ? '重新生成' : '开始运行'}
        </Act>
      </fieldset>
    </form> : <>
      <section className="workflow-result" aria-label={view.status === 'waiting' ? '待修订内容' : '运行结果'}>
        <h3>{view.status === 'waiting' ? (view.interaction?.label || '待处理内容') : '运行结果'}</h3>
        {view.can_act === false && view.status === 'waiting' && <p role="status">已进入独立审核员的待办。处理后可刷新查看进度。</p>}
        <WorkflowOutput value={payload} filename={view.run_id} paragraphs={view.preview_paragraphs}/>
        {view.status === 'waiting' && view.candidate?.source?.value &&
          <CandidateSource key={view.binding?.candidate_id} value={view.candidate.source.value} filename={view.run_id + '-source'}/>}
        {tokenScope === 'app' && view.can_act === false && view.status === 'waiting' &&
          <Act onClick={() => window.location.reload()}>刷新进度</Act>}
      </section>
      {view.status === 'waiting' && permitted.map(([name, action]) =>
        <WorkflowAction key={view.binding.wait_id + '/' + name} name={name} action={action} pending={pending}
          invoke={act} onEdit={() => setRetryAction(null)} />
      )}
    </>}
    {error && <p className="workflow-error" role="alert"><CircleAlert size={15}/>{error}</p>}
    {retryAction && <Act type="button" disabled={pending} onClick={() => sendAction(retryAction)}>
      重试「{retryAction.label}」
    </Act>}
  </div>;
}
