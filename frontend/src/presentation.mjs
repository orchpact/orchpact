// Interpret only versioned display properties. Permission and action data remain server-owned.
export function readPresentation(value = { version: 1 }) {
  if (value.version !== 1) throw new Error('当前前端不支持此应用的界面版本。');
  return { theme: value.theme || 'default', layout: value.layout || 'stack', fields: value.fields || {} };
}
