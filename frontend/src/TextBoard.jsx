import { useEffect, useState } from 'react';
import { Background, Controls, Handle, MarkerType, Position, ReactFlow, useNodesInitialized, useReactFlow, useStore } from '@xyflow/react';
import { ArrowDownToLine, CornerDownLeft, GitBranch, SquareTerminal, Undo2 } from 'lucide-react';

export const cardNames = { input: '应用输入', model: '文本模型', rule: '规则分支', return: '直接返回', revision: '人工修订' };
const icons = { input: ArrowDownToLine, model: SquareTerminal, rule: GitBranch, return: CornerDownLeft, revision: Undo2 };

function Card({ data, selected }) {
  const { card, def } = data, Icon = icons[card.kind];
  return <article className={'text-card ' + card.kind + (selected ? ' selected' : '')} data-node-id={card.id}>
    <div className="text-card-type"><Icon size={14}/>{cardNames[card.kind]}</div>
    <strong>{card.kind === 'input' ? def.application.title : card.id}</strong>
    {card.kind === 'rule' && <small>{def.resources[card.alias].interface}</small>}
    <div className="text-card-ports">
      {card.inputs.map(name => <div key={'in' + name} className="text-port in">
        <Handle type="target" position={Position.Left} id={name} aria-label={card.id + ' 输入 ' + name}/>{name}</div>)}
      {card.outputs.map(name => <div key={'out' + name} className="text-port out">
        {card.kind === 'input' && def.application.input_labels?.[name] ? def.application.input_labels[name] + ' · ' : ''}{name}
        <Handle type="source" position={Position.Right} id={name} aria-label={card.id + ' 输出 ' + name}/></div>)}
    </div>
  </article>;
}
function FitNodes({ count }) {
  const ready = useNodesInitialized(), { fitView } = useReactFlow();
  const width = useStore(state => state.width);
  useEffect(() => { if (ready && width) fitView({ padding: 0.16, maxZoom: 1 }); }, [ready, count, width, fitView]);
  return null;
}
const types = { textCard: Card };
const order = { input: 0, model: 1, rule: 2, return: 3, revision: 3 };

export default function TextBoard({ def, cards, wires, onWire, onSelect, selected }) {
  const [positions, setPositions] = useState({});
  useEffect(() => { setPositions({}); }, [def.application.id]);
  const rows = {};
  const nodes = cards.map(card => {
    const col = order[card.kind], row = rows[col] || 0;
    rows[col] = row + 1;
    return { id: card.id, type: 'textCard', selected: selected === card.id,
      data: { card, def }, position: positions[card.id] || { x: col * 235 + 25, y: 85 + row * 185 } };
  });
  const edges = wires.map(wire => ({ id: JSON.stringify(wire), source: wire.from, target: wire.to,
    sourceHandle: wire.outlet, targetHandle: wire.inlet, type: 'smoothstep',
    markerEnd: { type: MarkerType.ArrowClosed } }));
  return <ReactFlow key={def.application.id} nodes={nodes} edges={edges} nodeTypes={types} fitView
    minZoom={0.25} maxZoom={1.6} fitViewOptions={{ maxZoom: 1, padding: 0.22 }}
    onNodeClick={(_, node) => onSelect(node.id)}
    onNodesChange={changes => {
      const moves = changes.filter(change => change.type === 'position' && change.position);
      if (moves.length) setPositions(old => ({ ...old, ...Object.fromEntries(moves.map(m => [m.id, m.position])) }));
    }}
    onConnect={c => onWire(c.source, c.sourceHandle, c.target, c.targetHandle)}
    nodesConnectable elementsSelectable deleteKeyCode={null}>
    <FitNodes count={cards.length}/><Background color="var(--op-line)" gap={17} size={1}/><Controls showInteractive={false}/>
  </ReactFlow>;
}
