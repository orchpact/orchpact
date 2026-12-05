import { useEffect, useState } from 'react';
import { CircleAlert, History } from 'lucide-react';
import { api, SelectField } from './shared.jsx';
import { isFileValue } from './workflowFields.mjs';

function Ports({ values }) {
  return (
    <dl className="trace-ports">
      {Object.entries(values).map(([name, value]) => (
        <div key={name}>
          <dt><code>{name}</code></dt>
          <dd><pre>{typeof value === 'string' ? value : JSON.stringify(value, (_, item) =>
            isFileValue(item) ? '[' + item.media_type + ']' : item, 2)}</pre></dd>
        </div>
      ))}
    </dl>
  );
}

function RecordedCall({ call }) {
  const userMessage = call.messages?.find(message => message.role === 'user');
  return (
    <div className="trace-fields">
      <details>
        <summary>完整提示词</summary>
        <pre>{call.prompt}</pre>
      </details>
      <details>
        <summary>输入</summary>
        <Ports values={call.inputs} />
        {userMessage && <details className="trace-wire">
          <summary>用户消息原文</summary>
          {Array.isArray(userMessage.content) ? userMessage.content.map((part, index) => {
            if (part.type === 'text') return <pre key={index}>{part.text}</pre>;
            const src = part.image_url?.url;
            if (part.type === 'image_url' && /^data:image\/(jpeg|png);base64,/.test(src))
              return <img key={index} src={src} loading="lazy" width="180" alt={'模型输入图像（消息片段 ' + (index + 1) + '）'}/>;
            return null;
          }) : <pre>{userMessage.content}</pre>}
        </details>}
      </details>
      {call.raw_response != null && <details>
        <summary>模型原文</summary>
        <pre>{call.raw_response}</pre>
      </details>}
      {call.output != null && <details>
        <summary>节点输出</summary>
        <Ports values={call.output} />
      </details>}
      {call.status === 'invalid' && <p className="inline-error" role="alert">
        <CircleAlert size={15} />{call.error || '模型返回的内容未通过节点输出校验。'}
      </p>}
    </div>
  );
}

export default function NodeTrace({ runId, flow, node, compiledDigest }) {
  const [trace, setTrace] = useState(null);
  const [error, setError] = useState('');
  const [selected, setSelected] = useState(null);

  useEffect(() => {
    if (!runId) return;
    const controller = new AbortController();
    const path = '/api/runs/' + encodeURIComponent(runId) + '/trace/' + encodeURIComponent(flow) + '/' + encodeURIComponent(node);
    api(path, undefined, 'canvas', controller.signal)
      .then(data => {
        if (controller.signal.aborted) return;
        if (data.run_id !== runId || data.workflow !== flow || data.node !== node || !Array.isArray(data.calls))
          throw new Error('返回的记录与所选运行或节点不匹配。');
        setTrace(data);
      })
      .catch(e => { if (!controller.signal.aborted) setError(e.message); });
    return () => controller.abort();
  }, [runId, flow, node]);

  const calls = trace?.calls || [];
  const call = calls.find(item => item.sequence === selected) || calls.at(-1);
  return (
    <section className="inspect-section node-trace" aria-label="试运行记录">
      <h3><History size={14} aria-hidden="true" />试运行记录</h3>
      {runId && <div className="trace-origin">
        <span title={runId}>运行 <code>{runId.slice(0, 8)}</code></span>
        {trace && <span title={trace.program_sha256}>快照 <code>{trace.program_sha256.slice(0, 8)}</code></span>}
      </div>}
      {trace && compiledDigest && compiledDigest !== trace.program_sha256
        && <p className="hint">本次记录来自另一份编译快照。</p>}
      {error ? <p className="inline-error" role="alert"><CircleAlert size={15} />{error}</p>
        : !runId ? <p className="hint">试运行后可在这里查看模型调用。</p>
        : !trace ? <p className="hint" role="status">正在读取记录…</p>
        : !call ? <p className="hint">这次试运行没有该节点的调用记录。</p>
        : <>
          {calls.length > 1 && <SelectField label="选择节点调用" value={String(call.sequence)}
            options={calls.map((item, index) => ({
              value: String(item.sequence), label: '第 ' + (index + 1) + ' 次 · 调用序号 ' + item.sequence,
            }))} onChange={value => setSelected(Number(value))} />}
          <p className="trace-source">{call.source === 'offline' ? '离线模型' : '工作空间模型'} · 调用序号 {call.sequence}</p>
          <RecordedCall key={call.sequence} call={call} />
        </>}
    </section>
  );
}
