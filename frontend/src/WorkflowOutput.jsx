import { useEffect, useState } from 'react';
import { Act, download, downloadUrl } from './shared.jsx';
import { isFileValue } from './workflowFields.mjs';

const formats = new Map([
  ['video/mp4', ['.mp4', '下载 MP4']],
  ['text/plain', ['.txt', '下载文本']],
  ['application/vnd.openxmlformats-officedocument.wordprocessingml.document', ['.docx', '下载 Word']],
  ['application/pdf', ['.pdf', '下载 PDF']],
  ['image/png', ['.png', '下载 PNG']],
  ['image/jpeg', ['.jpg', '下载 JPEG']],
  ['application/zip', ['.zip', '下载 ZIP']],
]);

function FileOutput({ value, filename, paragraphs }) {
  const [url, setUrl] = useState('');
  const [error, setError] = useState('');
  const [extension, label] = formats.get(value.media_type) ?? ['.bin', '下载文件'];
  useEffect(() => {
    let objectUrl;
    try {
      const raw = atob(value.data);
      const bytes = new Uint8Array(raw.length);
      for (let i = 0; i < raw.length; i++) bytes[i] = raw.charCodeAt(i);
      objectUrl = URL.createObjectURL(new Blob([bytes], { type: value.media_type }));
      setError('');
      setUrl(objectUrl);
    } catch {
      setUrl('');
      setError('无法读取文件数据。');
    }
    return () => { if (objectUrl) URL.revokeObjectURL(objectUrl); };
  }, [value]);
  return <>
    {paragraphs?.length > 0 && <pre>{paragraphs.join('\n')}</pre>}
    {url && value.media_type === 'video/mp4' &&
      <video controls preload="metadata" aria-label="视频预览" className="workflow-video" src={url}/>}
    {error ? <p role="alert">{error}</p> : <Act onClick={() => downloadUrl(url, filename + extension)} disabled={!url}>{label}</Act>}
  </>;
}

function hasFile(value) {
  return isFileValue(value) || (!!value && typeof value === 'object' && Object.values(value).some(hasFile));
}

export default function WorkflowOutput({ value, filename, paragraphs, part = false }) {
  if (value === undefined) return null;
  if (isFileValue(value)) return <FileOutput value={value} filename={filename} paragraphs={paragraphs}/>;
  if (hasFile(value)) {
    return <dl className="workflow-artifacts">{Object.entries(value).map(([key, item]) =>
      <div key={key}><dt>{Array.isArray(value) ? Number(key) + 1 : key}</dt>
        <dd><WorkflowOutput value={item} filename={filename + '-' + key} part/></dd>
      </div>)}</dl>;
  }
  if (typeof value === 'string') return <>
    <pre>{value}</pre>
    {part && <Act onClick={() => download(new Blob([value], { type: 'text/plain;charset=utf-8' }), filename + '.txt')}>
      下载文本
    </Act>}
  </>;
  return <pre>{JSON.stringify(value, null, 2)}</pre>;
}
