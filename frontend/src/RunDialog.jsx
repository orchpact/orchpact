import { useEffect, useRef, useState } from 'react';
import {
  CheckCheck,
  CircleAlert,
  LoaderCircle,
  Play,
  RefreshCw,
  RotateCcw,
  X,
} from 'lucide-react';
import { api, Act, Mini, SelectField } from './shared.jsx';
import { pendingStartKeys, sendCommand, sendStart } from './commandKey.mjs';
import Candidate from './Candidate.jsx';
import { missingBindings, statusLabel } from './pluginCatalog.mjs';

export default function RunDialog({
  close,
  compiled,
  definition,
  savedRun,
  initialInputs,
  onRun,
  existing = false,
  resources,
  workspace,
  refresh,
  refreshing,
}) {
  const dialog = useRef(null);
  const formats = definition?.workflows[definition.application.entry].inputs.format;
  const [view, setView] = useState(existing ? savedRun : null),
    [topic, setTopic] = useState(initialInputs?.topic ?? '研发进展'),
    [material, setMaterial] = useState(initialInputs?.material ?? ''),
    [format, setFormat] = useState(initialInputs?.format ?? formats?.default ?? formats?.enum[0]),
    [note, setNote] = useState(''),
    [pending, setPending] = useState(false),
    [error, setError] = useState(''),
    [failedStart, setFailedStart] = useState(null);
  const formatAvailable = formats?.enum.includes(format);
  const blocked = view || !formatAvailable ? [] : missingBindings(definition, compiled, { topic, material, format }, resources);
  const edited = useRef(false);
  const inFlight = useRef(false),
    opener = useRef(null);
  useEffect(() => {
    const el = dialog.current;
    opener.current = document.activeElement;
    el.showModal();
    return () => {
      el.close();
      opener.current?.focus?.();
    };
  }, []);
  useEffect(() => {
    if (existing || initialInputs || !compiled) return;
    const keys = pendingStartKeys(workspace + '/runs');
    if (!keys.length) return;
    let active = true;
    api('/api/runs/failed-start-inputs', { program_sha256: compiled.program_sha256, request_keys: keys })
      .then(({ inputs, request_key }) => {
        if (!active || edited.current || !inputs || !keys.includes(request_key)) return;
        setTopic(inputs.topic);
        setMaterial(inputs.material);
        setFormat(inputs.format);
        setFailedStart({ details: { code: 'model_response_invalid' }, failedCommandKey: request_key });
        setError('已恢复上次运行的输入。模型返回的内容与工作流要求的格式不符。');
      })
      .catch(() => {
        if (active && !edited.current) setError('暂时无法恢复上次运行的输入。可重新打开运行面板。');
      });
    return () => { active = false; };
  }, [compiled, existing, initialInputs, workspace]);

  async function execute(kind, restart) {
    if (inFlight.current || (kind === 'start' && (!formatAvailable || blocked.length || refreshing))) return;
    edited.current = true;
    inFlight.current = true;
    setPending(true);
    setError('');
    setFailedStart(null);
    try {
      let response;
      if (kind === 'start')
        response = await sendStart(workspace + '/runs', {
          definition,
          program_sha256: compiled.program_sha256,
          inputs: { topic, material, format },
        }, body => api('/api/runs', body), restart);
      else {
        const data = { kind, fields: kind === 'revise' ? { note } : {}, binding: view.binding };
        const endpoint = '/api/runs/' + encodeURIComponent(view.run_id) + (kind === 'confirm' ? '/confirm' : '/actions');
        response = await sendCommand(workspace + endpoint, data, body => api(endpoint, body));
      }
      setView(response);
      onRun(response);
      setNote('');
    } catch (e) {
      if (kind === 'start' && e.details?.code === 'binding_unavailable') refresh();
      if (kind === 'start' && e.details?.code === 'model_response_invalid') setFailedStart(e);
      setError(e.message);
    } finally {
      inFlight.current = false;
      setPending(false);
    }
  }
  return (
    <dialog
      ref={dialog}
      className="run-dialog"
      aria-labelledby="run-title"
      onCancel={(e) => {
        e.preventDefault();
        if (!inFlight.current) close();
      }}
    >
      <header>
        <span className="run-header-icon">
          <Play size={19} />
        </span>
        <div>
          <span className="micro">报告助手</span>
          <h2 id="run-title">{view ? '报告运行' : '运行工作流'}</h2>
        </div>
        <Mini label="关闭运行面板" disabled={pending} onClick={close}>
          <X size={18} />
        </Mini>
      </header>
      <div className="dialog-content">
        {!view ? (
          <form
            onChange={() => {
              edited.current = true;
              setFailedStart(null);
              setError('');
            }}
            onSubmit={(e) => {
              e.preventDefault();
              execute('start');
            }}
          >
            <label className="field">
              报告主题
              <input required disabled={pending} value={topic} onChange={(e) => setTopic(e.target.value)} maxLength={500} />
            </label>
            <label className="field">
              参考材料
              <textarea
                required disabled={pending}
                value={material}
                onChange={(e) => setMaterial(e.target.value)}
                placeholder="输入本次报告所依据的材料"
                rows={4}
              />
            </label>
            <SelectField
              label="交付格式"
              value={format}
              invalid={!formatAvailable}
              onChange={setFormat}
              options={formats.enum.map((value) => ({
                value,
                label: { text: '纯文本', docx: 'Word 文档 (.docx)' }[value] || value,
              }))}
            />
            {!formatAvailable && (
              <p className="inline-error" role="alert">当前工作流不支持原记录的交付格式「{format}」。请选择本次交付格式。</p>
            )}
            {blocked.length > 0 && (
              <div className="binding-warning" role="alert">
                <div>
                  <CircleAlert size={16} />
                  <strong>当前工作空间缺少可用的插件绑定</strong>
                </div>
                {blocked.map((alias) => (
                  <p key={alias}>
                    <code>{alias}</code> · {resources.get(alias)?.interface}（
                    {statusLabel[resources.get(alias)?.status || 'unbound']}）
                  </p>
                ))}
                <p>请在「工作空间插件」中绑定所需插件到 {workspace}，或选择其他交付格式。</p>
                <Act type="button" onClick={refresh} disabled={refreshing}>
                  <RefreshCw size={14} />
                  刷新绑定
                </Act>
              </div>
            )}
            <div className="run-actions">
              <Act
                type={failedStart ? 'button' : 'submit'}
                onClick={failedStart ? () => execute('start', failedStart) : undefined}
                className="primary"
                disabled={
                  pending ||
                  refreshing ||
                  blocked.length > 0 ||
                  !compiled ||
                  !formatAvailable ||
                  !topic.trim() ||
                  !material.trim()
                }
              >
                {pending ? <LoaderCircle className="spin" size={15} /> : <Play size={15} />}{failedStart ? '重新生成（可能计费）' : '开始运行'}
              </Act>
            </div>
          </form>
        ) : (
          <>
            <Candidate view={view} />
            {view.status === 'waiting' && (
              <>
                <label className="field note">
                  修改意见
                  <textarea
                    value={note}
                    onChange={(e) => setNote(e.target.value)}
                    placeholder="说明需要修改的内容"
                    rows={2}
                  />
                </label>
                <div className="run-actions">
                  <Act disabled={pending || !note.trim()} onClick={() => execute('revise')}>
                    <RotateCcw size={15} />
                    提交修改
                  </Act>
                  <Act className="primary" disabled={pending} onClick={() => execute('confirm')}>
                    <CheckCheck size={15} />
                    确认交付
                  </Act>
                </div>
              </>
            )}
          </>
        )}
        {error && (
          <p className="inline-error" role="alert">
            <CircleAlert size={15} />
            {error}
          </p>
        )}
      </div>
    </dialog>
  );
}
