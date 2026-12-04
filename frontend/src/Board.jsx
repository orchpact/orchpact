import React from 'react';
import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import {
  ReactFlow,
  Background,
  Handle,
  Position,
  MarkerType,
  BaseEdge,
  getSmoothStepPath,
  getBezierPath,
  useReactFlow,
  useUpdateNodeInternals,
} from '@xyflow/react';
import { ChevronRight, Code2, Focus, GripVertical, Minus, Plus, Unplug, Workflow } from 'lucide-react';
import { edgeId } from './graph.mjs';
import { statusLabel } from './pluginCatalog.mjs';
import { kindInfo, flowLabel, nodeLabel, edgeName, Mini } from './shared.jsx';

function portSide(from, to) {
  if (!from || !to) return Position.Right;
  const dx = to.x - from.x,
    dy = to.y - from.y;
  if (Math.abs(dx) < 80 || Math.abs(dy) > Math.abs(dx) * 0.95) return dy < 0 ? Position.Top : Position.Bottom;
  return dx < 0 ? Position.Left : Position.Right;
}
function InstructionCard({ id, data, selected }) {
  const [choice, setChoice] = useState({});
  const refresh = useUpdateNodeInternals();
  const [label, Icon] = kindInfo[data.kind] || ['指令', Code2];
  const expanded = data.wiring;
  const connected = data.connected || [];
  const groups = Object.groupBy
    ? Object.groupBy(data.outputs, (out) => out.branch || '')
    : data.outputs.reduce((all, out) => {
        (all[out.branch || ''] ||= []).push(out);
        return all;
      }, {});
  useLayoutEffect(() => {
    refresh(id);
  }, [id, expanded, choice, data.enter, data.sides, refresh]);
  const pos = data.enter || Position.Left;
  const controls = data.controls || [];
  return (
    <article
      data-node-id={id}
      className={'instruction ' + data.kind + (selected ? ' chosen' : '') + (data.invalid ? ' invalid' : '')}
    >
      <Handle type="target" id="enter" position={pos} className="control-pin" title={'连接到 ' + id} />
      {data.loopTarget && (
        <Handle
          type="target"
          id="loop-enter"
          position={Position.Left}
          style={{ top: '75%' }}
          className="control-pin"
          title={'返回 ' + id}
        />
      )}
      <div className="node-meta">
        <span className={'symbol ' + data.kind}>
          <Icon size={14} />
        </span>
        <span>{label}</span>
        {data.kind === 'plugin' && data.bindingStatus !== 'bound' && (
          <span className="node-binding">{statusLabel[data.bindingStatus]}</span>
        )}
        <GripVertical size={12} className="node-drag" />
      </div>
      <div className="node-name">{nodeLabel({ id, data })}</div>
      <div className="node-signature">{data.target || data.op + ' · ' + id}</div>
      {controls.map((c) => {
        const side = data.sides?.[c.handle] || Position.Right;
        const same = controls
          .filter((x) => (data.sides?.[x.handle] || Position.Right) === side)
          .sort((a, b) => data.slotOrder[a.handle] - data.slotOrder[b.handle]);
        const index = same.findIndex((x) => x.handle === c.handle);
        const offset = same.length > 1 ? ((index + 1) * 100) / (same.length + 1) + '%' : undefined;
        return (
          <Handle
            key={c.handle}
            type="source"
            position={side}
            id={c.handle}
            className="control-pin out-pin"
            style={
              offset
                ? { [side === Position.Left || side === Position.Right ? 'top' : 'left']: offset }
                : undefined
            }
            title={id + '.' + (c.branch || 'next')}
          />
        );
      })}
      {expanded && (
        <div className="node-ports nodrag nopan">
          {data.inputs.map((input) => (
            <div key={input.handle} className="wire-port target-port">
              <Handle
                type="target"
                position={Position.Left}
                id={input.handle}
                title={'输入 ' + input.name}
                aria-label={id + ' 输入 ' + input.name}
              />
              <span>{input.role === 'argument' ? '调用' : '输入'}</span>
              <code>{input.name}</code>
            </div>
          ))}
          {Object.entries(groups).map(([branch, options]) => {
            const active =
              options.find((o) => o.handle === choice[branch]) ||
              options.find((o) => ['$out', '$event', '$accepted'].includes(o.ref)) ||
              options[0];
            return (
              <React.Fragment key={branch}>
                {connected
                  .filter((out) => out.branch === active.branch && out.handle !== active.handle)
                  .map((out) => (
                    <div key={out.handle} className="wire-port source-port">
                      <code title={out.ref}>{out.ref}</code>
                      <Handle
                        type="source"
                        position={Position.Right}
                        id={out.handle}
                        aria-label={id + ' 输出 ' + out.ref}
                        title={out.ref}
                      />
                    </div>
                  ))}
                <div className="wire-port source-port">
                  <span>{branch || '输出'}</span>
                  <select
                    aria-label={id + ' 输出引用' + (branch ? ' ' + branch : '')}
                    value={active.handle}
                    onChange={(e) => setChoice({ ...choice, [branch]: e.target.value })}
                  >
                    {options.map((o) => (
                      <option key={o.handle} value={o.handle}>
                        {o.ref}
                      </option>
                    ))}
                  </select>
                  <Handle
                    type="source"
                    position={Position.Right}
                    id={active.handle}
                    aria-label={id + ' 输出 ' + active.ref}
                    title={active.ref}
                  />
                </div>
              </React.Fragment>
            );
          })}
        </div>
      )}
    </article>
  );
}
function TransitionEdge(props) {
  const {
    sourceX,
    sourceY,
    targetX,
    targetY,
    sourcePosition,
    targetPosition,
    data,
    selected,
    markerEnd,
    id,
  } = props;
  let [path, x, y] = getSmoothStepPath({
    sourceX,
    sourceY,
    targetX,
    targetY,
    sourcePosition,
    targetPosition,
    borderRadius: 10,
    offset: 19,
  });
  if (data.loop) {
    const bottom = sourceY + 28,
      left = targetX - 29,
      r = 9;
    path =
      'M' +
      sourceX +
      ',' +
      sourceY +
      ' V' +
      (bottom - r) +
      ' Q' +
      sourceX +
      ',' +
      bottom +
      ' ' +
      (sourceX - r) +
      ',' +
      bottom +
      ' H' +
      (left + r) +
      ' Q' +
      left +
      ',' +
      bottom +
      ' ' +
      left +
      ',' +
      (bottom - r) +
      ' V' +
      (targetY + r) +
      ' Q' +
      left +
      ',' +
      targetY +
      ' ' +
      (left + r) +
      ',' +
      targetY +
      ' H' +
      targetX;
  }
  const branch = data.locator.branch;
  const labels = { text: '文本', docx: 'Word', confirm: '确认', revise: '修改' };
  return (
    <g
      data-testid={'edge-' + data.locator.node + '-' + (branch || 'next')}
      className={'transition' + (data.invalid ? ' invalid' : '') + (selected ? ' chosen' : '')}
    >
      <BaseEdge id={id} path={path} markerEnd={markerEnd} interactionWidth={21} />
      {branch != null && (
        <g className="branch-label" transform={`translate(${x},${y})`}>
          <rect x="-19" y="-8" width="38" height="16" rx="5" />
          <text textAnchor="middle" dominantBaseline="central">
            {labels[branch] || branch}
          </text>
        </g>
      )}
    </g>
  );
}
const nodeTypes = { instruction: InstructionCard };
function BindingEdge(props) {
  const [path] = getBezierPath(props);
  return (
    <g className={'binding-wire' + (props.data.invalid ? ' invalid' : '')}>
      <title>{props.data.title}</title>
      <BaseEdge id={props.id} path={path} markerEnd={props.markerEnd} interactionWidth={0} />
    </g>
  );
}
const edgeTypes = { transition: TransitionEdge, binding: BindingEdge };

function boundWires(graph, flowDefinition, selection, issue) {
  const visible = graph.edges.filter((edge) =>
    selection.type === 'edge' ? selection.id === edge.id : [edge.source, edge.target].includes(selection.id),
  );
  const wires = [],
    connected = {};
  for (const e of visible) {
    const from = graph.nodes.find((n) => n.id === e.source),
      to = graph.nodes.find((n) => n.id === e.target);
    if (!from || !to) continue;
    const mappings = e.data.args,
      dest = flowDefinition.nodes[e.target];
    for (const port of to.data.inputs) {
      let ref = mappings[port.name];
      if (port.role === 'argument') {
        ref = dest.CALL?.args[port.name];
        if (!ref) continue;
        if (!ref.startsWith('$in.')) {
          const [base, ...path] = ref.split('.');
          if (!Object.hasOwn(mappings, base.slice(1))) continue;
          ref = [mappings[base.slice(1)], ...path].join('.');
        }
      }
      const output = from.data.outputs.find((o) => o.ref === ref && o.branch === e.data.branch);
      if (!output) continue;
      const used = (connected[e.source] ||= []);
      if (!used.some((x) => x.handle === output.handle)) used.push(output);
      const invalid = issue?.edge && edgeId(issue.edge) === e.id && issue.edge.port === port.name;
      const title = ref + ' → ' + e.target + '.' + port.name;
      wires.push({
        id: 'binding/' + e.id + '/' + port.handle,
        source: e.source,
        target: e.target,
        sourceHandle: output.handle,
        targetHandle: port.handle,
        type: 'binding',
        selectable: false,
        reconnectable: false,
        focusable: false,
        ariaLabel: title,
        markerEnd: {
          type: MarkerType.ArrowClosed,
          color: invalid ? 'var(--op-danger-fg)' : 'var(--op-link)',
          width: 10,
          height: 10,
        },
        data: { title, invalid },
      });
    }
  }
  return { wires, connected };
}

export default function Board({
  graph,
  flowDefinition,
  positions,
  savePosition,
  choice,
  setChoice,
  wiring,
  setWiring,
  issue,
  connect,
  reconnect,
  flow,
}) {
  const { fitView, zoomIn, zoomOut } = useReactFlow();
  const [moving, setMoving] = useState({});
  const [zoom, setZoom] = useState(1);
  const sx = wiring ? 1.24 : 1,
    sy = wiring ? 1.68 : 1;
  const p = (n) => {
    const stored = positions[n.id] || n.position;
    return moving[n.id] || { x: stored.x * sx, y: stored.y * sy };
  };
  const previousMode = useRef(wiring);
  useEffect(() => {
    if (previousMode.current === wiring) return;
    previousMode.current = wiring;
    const frame = requestAnimationFrame(() =>
      requestAnimationFrame(() => fitView({ padding: 0.12, maxZoom: 1.04, duration: 180 })),
    );
    return () => cancelAnimationFrame(frame);
  }, [wiring, fitView]);
  const bindings = wiring ? boundWires(graph, flowDefinition, choice, issue) : { wires: [], connected: {} };
  const byId = Object.fromEntries(graph.nodes.map((n) => [n.id, n]));
  const selectedEdge = choice.type === 'edge' && graph.edges.find((e) => e.id === choice.id);
  const badId = issue?.edge ? edgeId(issue.edge) : null;
  const loops = new Set(
    graph.edges
      .filter((e) => {
        const src = byId[e.source],
          dst = byId[e.target];
        return (
          src &&
          dst &&
          src.data.kind === 'subflow' &&
          dst.data.kind === 'match' &&
          p(src).x > p(dst).x + 100 &&
          p(src).y > p(dst).y + 80
        );
      })
      .map((e) => e.id),
  );
  const nodes = graph.nodes.map((n) => {
    const incoming = graph.edges.filter((e) => e.target === n.id && !loops.has(e.id));
    const first = incoming.find((e) => Math.abs(p(byId[e.source]).y - p(n).y) < 35) || incoming[0];
    const enter = first ? portSide(p(n), p(byId[first.source])) : Position.Left;
    const sides = {},
      slotOrder = {};
    for (const e of graph.edges.filter((e) => e.source === n.id && byId[e.target])) {
      const target = p(byId[e.target]),
        side = loops.has(e.id) ? Position.Bottom : portSide(p(n), target);
      sides[e.sourceHandle] = side;
      slotOrder[e.sourceHandle] = side === Position.Top || side === Position.Bottom ? target.x : target.y;
    }
    return {
      ...n,
      position: p(n),
      selected: choice.type === 'node' && choice.id === n.id,
      ariaLabel: '节点 ' + n.id + ' ' + nodeLabel(n),
      data: {
        ...n.data,
        wiring,
        enter,
        sides,
        slotOrder,
        loopTarget: graph.edges.some((e) => e.target === n.id && loops.has(e.id)),
        connected: bindings.connected[n.id],
        invalid: !badId && issue?.node === n.id,
      },
    };
  });
  const edges = graph.edges
    .map((e) => ({
      ...e,
      type: 'transition',
      selected: selectedEdge?.id === e.id,
      markerEnd: {
        type: MarkerType.ArrowClosed,
        color:
          badId === e.id
            ? 'var(--op-danger-fg)'
            : selectedEdge?.id === e.id
              ? 'var(--op-edge-selected)'
              : 'var(--op-edge)',
        width: 13,
        height: 13,
      },
      targetHandle: loops.has(e.id) ? 'loop-enter' : e.targetHandle,
      data: { ...e.data, loop: loops.has(e.id), invalid: badId === e.id },
      ariaLabel: '编辑连线 ' + edgeName(e),
    }))
    .concat(bindings.wires);
  const fit = () => fitView({ padding: 0.16, maxZoom: 1.08, duration: 180 });
  return (
    <div className="board" aria-label="工作流画布">
      <ReactFlow
        nodes={nodes}
        edges={edges}
        nodeTypes={nodeTypes}
        edgeTypes={edgeTypes}
        fitView
        fitViewOptions={{ padding: 0.16, maxZoom: 1.08 }}
        minZoom={0.26}
        maxZoom={2.3}
        deleteKeyCode={null}
        onMoveEnd={(_, vp) => setZoom(vp.zoom)}
        onNodeClick={(_, n) => setChoice({ type: 'node', id: n.id })}
        onEdgeClick={(_, e) => e.type !== 'binding' && setChoice({ type: 'edge', id: e.id })}
        onNodesChange={(changes) => {
          const updates = changes.filter((c) => c.type === 'position' && c.position);
          if (updates.length)
            setMoving((prev) => ({ ...prev, ...Object.fromEntries(updates.map((c) => [c.id, c.position])) }));
        }}
        onNodeDragStop={(_, node) => {
          savePosition(node.id, { x: node.position.x / sx, y: node.position.y / sy });
          setMoving((prev) => {
            const next = { ...prev };
            delete next[node.id];
            return next;
          });
        }}
        onConnect={(c) =>
          connect({ ...c, targetHandle: c.targetHandle === 'loop-enter' ? 'enter' : c.targetHandle })
        }
        onReconnect={(old, c) =>
          reconnect(old, { ...c, targetHandle: c.targetHandle === 'loop-enter' ? 'enter' : c.targetHandle })
        }
        proOptions={{ hideAttribution: true }}
      >
        <Background gap={19} size={1.35} color="var(--grid)" />
      </ReactFlow>
      <div className="board-nav">
        <span className="board-breadcrumb">
          <Workflow size={14} /> {flowLabel(flow)} <ChevronRight size={12} />
          <code>{flow}</code>
        </span>
      </div>
      <div className="board-bottom">
        <div className="zoom-controls">
          <Mini label="缩小" onClick={() => zoomOut({ duration: 120 })}>
            <Minus />
          </Mini>
          <button className="zoom-level" title="适应画布" onClick={fit}>
            {Math.round(zoom * 100)}%
          </button>
          <Mini label="放大" onClick={() => zoomIn({ duration: 120 })}>
            <Plus />
          </Mini>
          <span />
          <Mini label="适应画布" onClick={fit}>
            <Focus />
          </Mini>
        </div>
        <button
          className={'wiring-switch' + (wiring ? ' on' : '')}
          aria-pressed={wiring}
          onClick={() => setWiring(!wiring)}
        >
          <Unplug size={14} />
          端口接线
        </button>
      </div>
    </div>
  );
}
