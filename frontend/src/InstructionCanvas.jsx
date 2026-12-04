import { useMemo, useState } from 'react';
import { ReactFlowProvider } from '@xyflow/react';
import Board from './Board.jsx';
import Inspector from './Inspector.jsx';
import { connectPorts, graphFor } from './graph.mjs';
import { workspaceResources } from './pluginCatalog.mjs';
import { SelectField } from './shared.jsx';

export default function InstructionCanvas({ def, original, catalog, mutate, diagnostic, error, footer }) {
  const [flow, setFlow] = useState(def.application.entry);
  const [choice, setChoice] = useState({ type: 'node', id: def.workflows[flow].entry });
  const [positions, setPositions] = useState({}), [wiring, setWiring] = useState(false);
  const graph = useMemo(() => graphFor(def, flow), [def, flow]);
  const resources = useMemo(() => workspaceResources(def, catalog), [def, catalog]);
  const issue = (diagnostic?.edge?.workflow || diagnostic?.workflow) === flow ? diagnostic : null;

  function switchFlow(name) {
    setFlow(name);
    setChoice({ type: 'node', id: def.workflows[name].entry });
  }
  function change(fn, selection) {
    mutate(fn);
    if (selection) setChoice(selection);
  }
  function reconnect(old, connection) {
    mutate(() => {
      if (connection.source !== old.source || connection.sourceHandle !== old.sourceHandle) {
        throw new Error('请选择当前输出分支的目标节点。');
      }
      return connectPorts(def, flow, connection);
    });
  }
  return <>
    <main className="text-surface"><header><h2>工作流画布</h2>
      <SelectField label="工作流" value={flow} options={Object.keys(def.workflows)} onChange={switchFlow}/></header>
      <ReactFlowProvider key={flow}>
        <Board graph={graph} flow={flow} flowDefinition={def.workflows[flow]} positions={positions[flow] || {}}
          savePosition={(id, point) => setPositions(old => ({ ...old, [flow]: { ...old[flow], [id]: point } }))}
          choice={choice} setChoice={setChoice} wiring={wiring} setWiring={setWiring} issue={issue}
          connect={c => mutate(() => connectPorts(def, flow, c))} reconnect={reconnect}/>
      </ReactFlowProvider>
      <footer role="status">{footer}</footer>
    </main>
    <div className="text-instruction-inspector">
      {error && <p className="inline-error" role="alert">{error}</p>}
      <Inspector def={def} original={original} flow={flow} graph={graph} choice={choice} setChoice={setChoice}
        change={change} switchFlow={switchFlow} issue={issue} resources={resources} showTrace={false}/>
    </div>
  </>;
}
