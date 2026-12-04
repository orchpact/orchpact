import { useEffect, useRef } from 'react';
import { Play, X } from 'lucide-react';
import { Mini } from './shared.jsx';
import WorkflowRun from './WorkflowRun.jsx';

export default function GenericTrialDialog({ title, definition, compiled, close, onRun, savedRun, apiBase, initialInputs }) {
  const dialog = useRef(null);
  const busy = useRef(false);
  useEffect(() => {
    const el = dialog.current;
    const opener = document.activeElement;
    el.showModal();
    return () => { el.close(); opener?.focus?.(); };
  }, []);
  const app = definition?.application;
  return <dialog className="run-dialog" ref={dialog} aria-labelledby="workflow-trial-title"
    onCancel={e => { e.preventDefault(); if (!busy.current) close(); }}>
    <header><span className="run-header-icon"><Play size={18}/></span>
      <div><span className="micro">{title}</span><h2 id="workflow-trial-title">试运行</h2></div>
      <Mini label="关闭试运行" onClick={() => { if (!busy.current) close(); }}><X size={16}/></Mini>
    </header>
    <div className="dialog-content">
      <WorkflowRun endpoint={apiBase} tokenScope="canvas" inputs={app ? definition.workflows[app.entry].inputs : {}}
        types={definition?.types} labels={app?.input_labels} actions={savedRun?.actions ?? definition?.review?.actions} initial={savedRun}
        trial={savedRun ? undefined : { definition, program_sha256: compiled.program_sha256 }} onRun={onRun} initialInputs={initialInputs}
        onBusy={value => { busy.current = value; }} />
    </div>
  </dialog>;
}
