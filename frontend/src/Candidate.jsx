import { ArrowDownToLine, ClipboardCheck, FileText, FileType2 } from 'lucide-react';
import { Act, download } from './shared.jsx';

export default function Candidate({ view }) {
  const c = view.candidate;
  if (!c) return <pre>{JSON.stringify(view.result, null, 2)}</pre>;
  const record = c.source.value,
    file = typeof c.payload?.data === 'string' && typeof c.payload.media_type === 'string',
    fileLabel = c.tag === 'docx' ? 'Word' : c.tag,
    paragraphs = view.preview_paragraphs;
  const title = file ? paragraphs?.[0] : record.title;
  const body = file ? paragraphs?.slice(1).join('\n') : c.payload;
  function save() {
    const bytes = file ? Uint8Array.from(atob(c.payload.data), (ch) => ch.charCodeAt(0)) : c.payload;
    download(
      new Blob([bytes], { type: file ? c.payload.media_type : 'text/plain;charset=utf-8' }),
      'report-' +
        view.binding.candidate_id.slice(0, 8) +
        (file ? '.' + (/^[a-z0-9]{1,10}$/i.test(c.tag) ? c.tag : 'bin') : '.txt'),
    );
  }
  return (
    <>
      <div className={'review-pill' + (view.status === 'completed' ? ' accepted' : '')}>
        <ClipboardCheck size={14} />
        {view.status === 'completed' ? '交付已验收' : '等待审阅'}
      </div>
      <div className="paper">
        <div className="doc-format">
          {file ? <FileType2 size={17} /> : <FileText size={17} />} {file ? fileLabel + ' 文档' : '文本报告'}
        </div>
        <h3>{title || (file ? fileLabel + ' 文件预览' : '文本报告')}</h3>
        <p>{body ?? '下载本版文件查看完整内容。'}</p>
      </div>
      <div className="download-row">
        <code title={view.binding.candidate_id}>稿件 {view.binding.candidate_id.slice(0, 8)}</code>
        <Act onClick={save}>
          <ArrowDownToLine size={14} />
          {file ? '下载 ' + fileLabel : '下载文本'}
        </Act>
      </div>
    </>
  );
}
