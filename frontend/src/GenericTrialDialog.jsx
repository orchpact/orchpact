import { useEffect, useRef } from 'react';
import { Play, X } from 'lucide-react';
import { Mini } from './shared.jsx';
import { workspaceResources } from './pluginCatalog.mjs';
import WorkflowRun from './WorkflowRun.jsx';

export default function GenericTrialDialog({ title, definition, compiled, close, onRun, savedRun, apiBase, initialInputs, catalog }) {
  const dialog = useRef(null);
  const busy = useRef(false);
  useEffect(() => {
    const el = dialog.current;
    const opener = document.activeElement;
    el.showModal();
    return () => { el.close(); opener?.focus?.(); };
  }, []);
  const app = definition?.application;
  const resources = definition && catalog ? workspaceResources(definition, catalog) : null;
  const requirements = resources ? (compiled?.requirements || []).map(part => ({
    inputs: part.inputs, missing: part.required_resources.filter(alias =>
      definition.resources[alias]?.kind === 'plugin' && resources.get(alias)?.status !== 'bound')
  })) : [];
  return <dialog className="run-dialog" ref={dialog} aria-labelledby="workflow-trial-title"
    onCancel={e => { e.preventDefault(); if (!busy.current) close(); }}>
    <header><span className="run-header-icon"><Play size={18}/></span>
      <div><span className="micro">{title}</span><h2 id="workflow-trial-title">试运行</h2></div>
      <Mini label="关闭试运行" onClick={() => { if (!busy.current) close(); }}><X size={16}/></Mini>
    </header>
    <div className="dialog-content">
      <WorkflowRun endpoint={apiBase} tokenScope="canvas" inputs={app ? definition.workflows[app.entry].inputs : {}}
        requirements={requirements} presentation={definition?.presentation} types={definition?.types} labels={app?.input_labels} actions={savedRun?.actions ?? definition?.review?.actions} initial={savedRun}
        trial={savedRun ? undefined : { definition, program_sha256: compiled.program_sha256 }} onRun={onRun} initialInputs={initialInputs}
        onBusy={value => { busy.current = value; }} />
    </div>
  </dialog>;
}
