import { useState } from 'react';
import { Modal } from './WorkspaceApps.jsx';
import { Act, SelectField } from './shared.jsx';

export default function PresentationEditor({ def, save, close }) {
  const [view, setView] = useState(() => ({ version: 1, theme: 'default', layout: 'stack', fields: {}, ...def.presentation }));
  const inputs = def.workflows[def.application.entry].inputs;
  return <Modal title="应用外观" close={close}>
    <form className="text-form" onSubmit={event => { event.preventDefault(); save({ ...def, presentation: view }); close(); }}>
      <SelectField label="默认主题" value={view.theme}
        options={[{value:'default',label:'跟随系统'}, {value:'contrast',label:'高对比度'}]}
        onChange={theme => setView({ ...view, theme })}/>
      <SelectField label="输入表单布局" value={view.layout}
        options={[{value:'stack',label:'单列'}, {value:'columns',label:'双列'}]}
        onChange={layout => setView({ ...view, layout })}/>
      {Object.entries(inputs).filter(([,type]) => ['Text', 'NonemptyText'].includes(type)).map(([name]) =>
        <SelectField key={name} label={def.application.input_labels?.[name] || name} value={view.fields[name] || 'multiline'}
          options={[{value:'line',label:'单行文本'}, {value:'multiline',label:'多行文本'}]}
          onChange={widget => setView({ ...view, fields: { ...view.fields, [name]: widget } })}/>)}
      <Act className="primary" type="submit">应用到草稿</Act>
    </form>
  </Modal>;
}
