import {
  ArrowUpRight,
  Box,
  ChevronDown,
  CircleDot,
  ClipboardCheck,
  GitBranch,
  SquareTerminal,
  Workflow,
  X,
} from 'lucide-react';
import { Button } from './components/ui/button';

const names = { 'report@3': '主流程', 'write@2': '撰写子流程', 'revise@2': '修订子流程' };
export const nodeNames = {
  start: '撰写初稿',
  choose: '交付格式',
  wait_text: '文本预览',
  render: '生成 Word',
  wait_word: 'Word 预览',
  route: '审阅动作',
  rewrite: '修订稿件',
  accept: '确认定稿',
  done: '返回结果',
  outline: '列提纲',
  compose: '撰写稿件',
  edit: '修改稿件',
};
export const kindInfo = {
  subflow: ['子流程', Workflow],
  plugin: ['插件', Box],
  model: ['文本模型', SquareTerminal],
  match: ['条件分支', GitBranch],
  await: ['等待审阅', CircleDot],
  accept: ['验收', ClipboardCheck],
  return: ['返回', ArrowUpRight],
};
export const flowLabel = (id) => names[id] || id;
export const nodeLabel = (node) => node.data.interactionLabel || nodeNames[node.id] || node.data.title || node.id;
export const locName = (loc) => (loc.branch == null ? loc.node + '.next' : loc.node + '.' + loc.branch);
export const edgeName = (edge) => locName(edge.data.locator) + ' → ' + edge.target;

export function download(blob, filename) {
  const url = URL.createObjectURL(blob);
  const a = Object.assign(document.createElement('a'), { href: url, download: filename });
  document.body.append(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1500);
}
export async function api(path, body, tokenScope = 'canvas', signal) {
  const opts =
    body === undefined
      ? {}
      : {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            [tokenScope === 'app' ? 'X-App-Token' : 'X-Canvas-Token']:
              document.querySelector(`meta[name="${tokenScope}-token"]`)?.content || '',
          },
          body: JSON.stringify(body),
        };
  const response = await fetch(path, { ...opts, signal });
  let value;
  try {
    value = await response.json();
  } catch {
    throw new Error('服务返回了无法读取的响应。');
  }
  if (!response.ok)
    throw Object.assign(new Error(value.error || value.message || '请求失败'), { details: value });
  return value;
}
export const Act = ({ children, className = '', ...rest }) => (
  <Button className={'btn ' + className} {...rest}>
    {children}
  </Button>
);
export const Mini = ({ label, children, ...rest }) => (
  <button className="mini-button" title={label} aria-label={label} {...rest}>
    {children}
  </button>
);

export function SelectField({ label, aria, value, onChange, options, invalid = false }) {
  const present = options.some((option) => (typeof option === 'string' ? option : option.value) === value);
  return (
    <label className={'field' + (invalid ? ' field-invalid' : '')}>
      <span>{label}</span>
      <span className="select-wrap">
        <select aria-label={aria || label} value={value ?? ''} onChange={(e) => onChange(e.target.value)}>
          {!present && <option value={value ?? ''}>{value || '选择来源'}</option>}
          {options.map((option) => {
            const v = typeof option === 'string' ? option : option.value;
            const t = typeof option === 'string' ? option : option.label;
            return (
              <option key={v} value={v}>
                {t}
              </option>
            );
          })}
        </select>
        <ChevronDown size={13} />
      </span>
    </label>
  );
}
