"use client";

/**
 * Sonara Visualizer (Phase 44), editor: the node graph, on @xyflow/react (its own canvas and node types; from Flow only the
 * theme's variables). Graph nodes on the left, and every layer as a node whose inputs are what can be moved; a wire into
 * one is an output node in the document. Wires are checked by the engine's own rules and refused with a reason; values
 * on wires and outputs are live, from the preview's analysis. Loaded only when the tab is opened.
 *
 * Keyboard: Tab reaches the nodes (Enter selects, arrows move), the panel beside the canvas connects, adds and removes;
 * Ctrl+C and Ctrl+V copy and paste the chosen nodes.
 */
import "@xyflow/react/dist/style.css";
import {
  Background,
  BackgroundVariant,
  BaseEdge,
  Controls,
  EdgeLabelRenderer,
  getBezierPath,
  Handle,
  Position,
  ReactFlow,
  ReactFlowProvider,
  useReactFlow,
  type Connection,
  type Edge,
  type EdgeChange,
  type EdgeProps,
  type Node,
  type NodeChange,
  type NodeProps,
} from "@xyflow/react";
import { AudioLines, ClipboardPaste, Copy, LayoutGrid, Plus, Trash2 } from "lucide-react";
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";
import { GRAPH_THEME_VARS } from "@/components/graph/theme-vars";
import { Button } from "@/components/ui/button";
import { DropdownMenu, DropdownMenuContent, DropdownMenuGroup, DropdownMenuItem, DropdownMenuLabel, DropdownMenuSeparator, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { SelectField } from "@/components/ui/fields";
import { cn } from "@/lib/utils";
import { toCss } from "@/lib/visualizer/scene/color";
import { GraphProgram } from "@/lib/visualizer/scene/graph";
import { LIMITS } from "@/lib/visualizer/scene/limits";
import { NODES, nodeByType, type PortType } from "@/lib/visualizer/scene/nodes";
import { PaletteState, resolvePalette } from "@/lib/visualizer/scene/palette";
import { arrange } from "@/lib/viz-app/editor/arrange";
import { setGraph } from "@/lib/viz-app/editor/edit";
import { problemsAt } from "@/lib/viz-app/editor/fields";
import { targetLabel } from "@/lib/viz-app/editor/targets";
import { addNode, canAddNode, connectPorts, copyNodes, disconnect, graphView, moveNodes, nodeKey, pasteNodes, readClip, removeNodes, setNodeParams, type Clip, type GraphView, type ViewEdge, type ViewNode } from "@/lib/viz-app/editor/graph-view";
import { useEditor } from "../context";
import { ParamField } from "../fields/param-field";

const GROUP_WORDS: Record<string, string> = { sound: "Sound", time: "Time", math: "Numbers", shape: "Shaping", color: "Colors" };
const PORT_COLORS: Record<PortType, string> = { number: "var(--foreground)", trigger: "var(--warning, #d97706)", color: "var(--brand)" };

type VizNode = Node<{ view: ViewNode }, "viz">;
type Wire = Edge<{ live: string; type: PortType }, "wire">;

const Unfold = createContext<(group: string) => void>(() => undefined);

function VizNodeView({ data, selected }: NodeProps<VizNode>) {
  const n = data.view;
  const unfold = useContext(Unfold);
  return (
    <div className={cn("min-w-44 max-w-64 rounded-xl border border-border bg-card text-xs text-card-foreground shadow-sm", n.kind === "target" && "bg-muted", selected && "ring-2 ring-ring")}>
      <div className="border-b border-border px-3 py-1.5 text-sm font-medium">{n.title}</div>
      <div className="grid py-1">
        {n.inputs.map((p) => (
          <div key={p.id} className="relative flex items-center gap-2 py-1 pr-3 pl-4">
            <Handle type="target" position={Position.Left} id={p.id} style={{ background: PORT_COLORS[p.type] }} />
            <span className="min-w-0 truncate" title={p.reacts ? `${p.label}: reacts to music already` : p.label}>
              {p.label}
            </span>
            {p.reacts && (
              <>
                <AudioLines className="size-3 shrink-0 text-muted-foreground" aria-hidden />
                <span className="sr-only">reacts to music already</span>
              </>
            )}
          </div>
        ))}
        {n.outputs.map((p) => (
          <div key={p.id} className="relative flex items-center justify-end gap-2 py-1 pr-4 pl-3">
            <span data-live={`${n.id}.${p.id}`} data-type={p.type} className="min-w-8 text-right text-muted-foreground tabular-nums" />
            <span className="min-w-0 truncate" title={p.label}>
              {p.label}
            </span>
            <Handle type="source" position={Position.Right} id={p.id} style={{ background: PORT_COLORS[p.type] }} />
          </div>
        ))}
        {n.kind === "target" && (n.total ?? 0) > n.inputs.length && (
          <button type="button" className="nodrag mx-2 my-1 rounded-md px-2 py-0.5 text-left text-muted-foreground outline-none hover:bg-background focus-visible:ring-2 focus-visible:ring-ring" onClick={() => unfold(n.id)}>
            All {n.total} values
          </button>
        )}
      </div>
    </div>
  );
}

function WireView({ id, sourceX, sourceY, targetX, targetY, sourcePosition, targetPosition, data, selected, markerEnd }: EdgeProps<Wire>) {
  const [path, x, y] = getBezierPath({ sourceX, sourceY, targetX, targetY, sourcePosition, targetPosition });
  return (
    <>
      <BaseEdge id={id} path={path} markerEnd={markerEnd} style={{ stroke: data?.type === "trigger" ? PORT_COLORS.trigger : undefined, strokeDasharray: data?.type === "trigger" ? "4 3" : undefined, strokeWidth: selected ? 3 : 2 }} />
      <EdgeLabelRenderer>
        <span
          data-live={data?.live}
          data-type={data?.type}
          className="pointer-events-none absolute rounded bg-card px-1 text-[0.65rem] text-muted-foreground tabular-nums shadow-sm"
          style={{ transform: `translate(-50%, -50%) translate(${x}px, ${y}px)` }}
        />
      </EdgeLabelRenderer>
    </>
  );
}

const NODE_TYPES = { viz: VizNodeView };
const EDGE_TYPES = { wire: WireView };

/** Everything another port could connect to from this output, grouped for a select. */
function partners(view: GraphView, from: ViewNode, port: { id: string; type: PortType }) {
  const out: { value: string; label: string }[] = [];
  for (const n of view.nodes) {
    if (n.key === from.key) continue;
    for (const p of n.inputs) if (p.type === port.type) out.push({ value: `${n.key}|${p.id}`, label: `${n.title}: ${p.label}${p.reacts ? " (reacts to music already)" : ""}` });
  }
  return out;
}

function Panel({ view, selected, onSelect, onConnect, problem }: { view: GraphView; selected: ViewNode | null; onSelect(key: string | null): void; onConnect(from: { node: string; port: string }, to: { node: string; port: string }): void; problem: string | null }) {
  const { doc, change, refused } = useEditor();
  const graph = doc.scene.graph;
  const node = selected?.kind === "node" ? graph?.nodes.find((n) => n.id === selected.id) : undefined;
  const definition = node ? nodeByType(node.type) : null;
  const [choice, setChoice] = useState<Record<string, string>>({});
  const wires = view.edges.filter((e) => selected && (e.from.node === selected.key || e.to.node === selected.key));
  const outputs = wires.filter((w) => w.output).map((w) => graph?.nodes.find((n) => n.id === w.output)).filter(Boolean);
  const title = (key: string) => view.nodes.find((n) => n.key === key)?.title ?? key;
  const portLabel = (key: string, port: string, side: "in" | "out") => (side === "in" ? view.nodes.find((n) => n.key === key)?.inputs : view.nodes.find((n) => n.key === key)?.outputs)?.find((p) => p.id === port)?.label ?? port;

  return (
    <aside className="grid content-start gap-4 text-sm" aria-label="The chosen node">
      <p role="status" aria-live="polite" className={cn("min-h-5 text-[0.8rem]", problem ? "text-destructive" : "text-muted-foreground")}>
        {problem ?? ""}
      </p>
      {!selected && view.nodes.every((n) => n.kind !== "node") && (
        <p className="text-muted-foreground">No nodes yet. Add one with “Add a node”, then connect it to something a layer has: drag from its right edge, or choose it and pick from “Connect … to”.</p>
      )}
      {!selected && view.nodes.some((n) => n.kind === "node") && (
        <div className="grid gap-2">
          <p className="text-muted-foreground">Choose a node to change it and connect it, here or on the canvas:</p>
          <ul className="grid gap-1">
            {view.nodes
              .filter((n) => n.kind === "node")
              .map((n) => (
                <li key={n.key}>
                  <button type="button" onClick={() => onSelect(n.key)} className="rounded-sm text-left underline-offset-2 outline-none hover:underline focus-visible:ring-2 focus-visible:ring-ring">
                    {n.title} <span className="text-muted-foreground">({n.id})</span>
                  </button>
                </li>
              ))}
          </ul>
        </div>
      )}
      {selected && (
        <div className="grid gap-4">
          <div>
            <div className="flex items-center justify-between gap-2">
              <h3 className="font-semibold">{selected.title}</h3>
              <Button type="button" variant="ghost" size="sm" onClick={() => onSelect(null)}>
                All nodes
              </Button>
            </div>
            {definition?.help && <p className="text-[0.8rem] text-muted-foreground">{definition.help}</p>}
            {selected.kind === "target" && <p className="text-[0.8rem] text-muted-foreground">What a node can move here. Wires come in from the left.</p>}
          </div>
          {node && definition && definition.params.length > 0 && (
            <div className="grid gap-3">
              {definition.params.map((spec) => (
                <ParamField
                  key={spec.key}
                  spec={spec}
                  path={`graph.${node.id}.${spec.key}`}
                  value={node.params[spec.key]}
                  plain
                  onChange={(value) => change((d) => setGraph(d, setNodeParams(d.scene.graph!, node.id, { ...node.params, [spec.key]: value })), `node:${node.id}.${spec.key}`)}
                />
              ))}
            </div>
          )}
          {selected.outputs.map((port) => {
            const options = partners(view, selected, port);
            const key = `${selected.key}|${port.id}`;
            return (
              <div key={port.id} className="grid gap-1.5">
                <label htmlFor={`viz-connect-${port.id}`} className="font-medium">
                  Connect {port.label} to
                </label>
                <div className="flex gap-2">
                  <SelectField id={`viz-connect-${port.id}`} className="min-w-0 flex-1" value={choice[key] ?? ""} onValueChange={(v) => setChoice((c) => ({ ...c, [key]: v }))} options={options} placeholder="Choose an input" />
                  <Button
                    type="button"
                    variant="outline"
                    disabled={!choice[key]}
                    onClick={() => {
                      const [node, input] = choice[key].split("|");
                      onConnect({ node: selected.key, port: port.id }, { node, port: input });
                      setChoice((c) => ({ ...c, [key]: "" }));
                    }}
                  >
                    Connect
                  </Button>
                </div>
              </div>
            );
          })}
          {wires.length > 0 && (
            <div className="grid gap-1.5">
              <p className="font-medium">Wires</p>
              <ul className="grid gap-1">
                {wires.map((w) => (
                  <li key={w.key} className="flex items-center justify-between gap-2">
                    <span className="min-w-0 truncate">
                      {title(w.from.node)}: {portLabel(w.from.node, w.from.port, "out")} → {title(w.to.node)}: {portLabel(w.to.node, w.to.port, "in")}
                    </span>
                    <Button type="button" variant="ghost" size="icon" className="size-7" aria-label="Take this wire away" onClick={() => change((d) => setGraph(d, disconnect(d.scene, w.key)))}>
                      <Trash2 className="size-3.5" aria-hidden />
                    </Button>
                  </li>
                ))}
              </ul>
            </div>
          )}
          {outputs.map((o) =>
            o ? (
              <div key={o.id} className="grid gap-3 rounded-md border border-border p-2">
                <div>
                  <p className="text-[0.8rem] font-medium">How it moves {targetLabel(doc.scene, String(o.params.target ?? ""))}</p>
                  <p className="text-[0.8rem] text-muted-foreground">What comes in on the wire, 0 to 1, becomes the range from “At 0” to “At 1”.</p>
                </div>
                {nodeByType(o.type)!
                  .params.filter((s) => s.key !== "target")
                  .map((spec) => (
                    <ParamField key={spec.key} spec={spec} path={`graph.${o.id}.${spec.key}`} value={o.params[spec.key]} plain onChange={(value) => change((d) => setGraph(d, setNodeParams(d.scene.graph!, o.id, { ...o.params, [spec.key]: value })), `node:${o.id}.${spec.key}`)} />
                  ))}
              </div>
            ) : null,
          )}
          {node && (
            <>
              {problemsAt(refused, `node:${node.id}`).length > 0 && <p className="text-[0.8rem] text-destructive">{problemsAt(refused, `node:${node.id}`).join(" ")}</p>}
              <Button type="button" variant="outline" size="sm" className="justify-self-start" onClick={() => change((d) => setGraph(d, removeNodes(d.scene.graph, [node.id])))}>
                <Trash2 className="size-4" aria-hidden />
                Remove this node
              </Button>
            </>
          )}
        </div>
      )}
    </aside>
  );
}

function Canvas() {
  const { doc, change, feed, refused } = useEditor();
  const rf = useReactFlow<VizNode, Wire>();
  const wrapper = useRef<HTMLDivElement>(null);
  const [unfolded, setUnfolded] = useState<ReadonlySet<string>>(() => new Set());
  const [selected, setSelected] = useState<ReadonlySet<string>>(() => new Set());
  const [dragged, setDragged] = useState<Record<string, { x: number; y: number }>>({});
  const [problem, setProblem] = useState<string | null>(null);
  const clip = useRef<Clip | null>(null);
  const graph = doc.scene.graph;
  const view = useMemo(() => graphView(doc.scene, undefined, unfolded), [doc.scene, unfolded]);
  const realNodes = graph?.nodes.filter((n) => nodeByType(n.type)?.group !== "output").length ?? 0;

  const nodes: VizNode[] = useMemo(
    () =>
      view.nodes.map((n) => ({
        id: n.key,
        type: "viz" as const,
        position: dragged[n.key] ?? { x: n.x, y: n.y },
        data: { view: n },
        draggable: n.kind === "node",
        deletable: n.kind === "node",
        selected: selected.has(n.key),
        ariaLabel: n.kind === "node" ? `Node ${n.title}` : `${n.title}: what can be moved`,
      })),
    [view, dragged, selected],
  );
  const edges: Wire[] = useMemo(
    () =>
      view.edges.map((e: ViewEdge) => ({
        id: e.key,
        type: "wire" as const,
        source: e.from.node,
        sourceHandle: e.from.port,
        target: e.to.node,
        targetHandle: e.to.port,
        selected: selected.has(e.key),
        data: { live: `${view.nodes.find((n) => n.key === e.from.node)?.id}.${e.from.port}`, type: e.type },
      })),
    [view, selected],
  );

  // Fit the whole graph when nodes come or go (the layers' column moves right as the graph grows) and whenever the canvas
  // changes width, until the person moves the view. React Flow waits with the fit until new nodes are measured.
  const touched = useRef(false);
  const layout = view.nodes.map((n) => (n.kind === "target" ? `${n.key}@${n.x}` : n.key)).join(" ");
  useEffect(() => {
    if (!touched.current) void rf.fitView({ padding: 0.15, maxZoom: 1 });
  }, [layout, rf]);
  useEffect(() => {
    const el = wrapper.current;
    if (!el) return;
    let width = el.clientWidth;
    const watch = new ResizeObserver(() => {
      if (el.clientWidth === width) return;
      width = el.clientWidth;
      if (!touched.current) void rf.fitView({ padding: 0.15, maxZoom: 1 });
    });
    watch.observe(el);
    return () => watch.disconnect();
  }, [rf]);

  // Live values from the preview's analysis, written straight into the canvas.
  const program = useMemo(() => {
    if (!graph?.nodes.length) return null;
    const palette = new PaletteState();
    palette.set(resolvePalette(doc.scene.palette), 0);
    try {
      return new GraphProgram(graph, palette, null);
    } catch {
      return null;
    }
  }, [graph, doc.scene.palette]);
  useEffect(() => {
    const root = wrapper.current;
    if (!program || !root) return;
    let last = 0;
    let time = 0;
    return feed.listen((frame, now) => {
      const dt = last ? Math.min(0.1, (now - last) / 1000) : 0;
      last = now;
      time += dt;
      program.run(frame, dt, time);
      for (const el of root.querySelectorAll<HTMLElement>("[data-live]")) {
        const port = el.dataset.live ?? "";
        if (el.dataset.type === "color") {
          const c = program.color(port);
          el.style.background = c ? toCss(c) : "";
          el.textContent = c ? "\u00a0\u00a0\u00a0" : "";
        } else if (el.dataset.type === "trigger") {
          const v = program.value(port);
          el.textContent = v !== null && v > 0 ? "●" : "○";
        } else {
          const v = program.value(port);
          el.textContent = v === null ? "" : Math.abs(v) >= 100 ? v.toFixed(0) : v.toFixed(2);
        }
      }
    }, program.needs);
  }, [program, feed]);

  const connect = useCallback(
    (from: { node: string; port: string }, to: { node: string; port: string }) => {
      const result = connectPorts(doc.scene, view, from, to);
      if ("problem" in result) {
        setProblem(`Not connected: ${result.problem}`);
        return;
      }
      setProblem(null);
      change((d) => setGraph(d, result.graph));
    },
    [doc.scene, view, change],
  );

  const onNodesChange = (changes: NodeChange<VizNode>[]) => {
    const removed: string[] = [];
    const done: Record<string, { x: number; y: number }> = {};
    let next = selected;
    for (const c of changes) {
      if (c.type === "position" && c.position) {
        if (c.dragging) setDragged((d) => ({ ...d, [c.id]: c.position! }));
        else done[c.id] = c.position;
      } else if (c.type === "position" && c.dragging === false) {
        const at = dragged[c.id];
        if (at) done[c.id] = at;
      } else if (c.type === "select") {
        next = new Set(next);
        if (c.selected) (next as Set<string>).add(c.id);
        else (next as Set<string>).delete(c.id);
      } else if (c.type === "remove") {
        const n = view.nodes.find((v) => v.key === c.id);
        if (n?.kind === "node") removed.push(n.id);
      }
    }
    if (next !== selected) setSelected(next);
    const places = Object.fromEntries(
      Object.entries(done)
        .map(([key, at]) => [view.nodes.find((v) => v.key === key && v.kind === "node")?.id, at] as const)
        .filter(([id]) => id),
    ) as Record<string, { x: number; y: number }>;
    if (Object.keys(places).length && graph) {
      change((d) => setGraph(d, moveNodes(d.scene.graph!, places)));
      setDragged((d) => {
        const rest = { ...d };
        for (const key of Object.keys(done)) delete rest[key];
        return rest;
      });
    }
    if (removed.length) change((d) => setGraph(d, removeNodes(d.scene.graph, removed)));
  };

  const onEdgesChange = (changes: EdgeChange<Wire>[]) => {
    let next = selected;
    for (const c of changes) {
      if (c.type === "select") {
        next = new Set(next);
        if (c.selected) (next as Set<string>).add(c.id);
        else (next as Set<string>).delete(c.id);
      } else if (c.type === "remove") change((d) => setGraph(d, disconnect(d.scene, c.id)));
    }
    if (next !== selected) setSelected(next);
  };

  const chosenIds = () => [...selected].map((key) => view.nodes.find((n) => n.key === key && n.kind === "node")?.id).filter((id): id is string => Boolean(id));

  const add = (type: string) => {
    const rect = wrapper.current?.getBoundingClientRect();
    const at = rect ? rf.screenToFlowPosition({ x: rect.left + rect.width / 3, y: rect.top + rect.height / 3 }) : { x: 0, y: 0 };
    // Not on top of another node: a little lower each time.
    const near = (y: number) => (graph?.nodes ?? []).some((n) => Math.abs(n.x - at.x) < 120 && Math.abs(n.y - y) < 70);
    let y = at.y;
    for (let i = 0; i < 12 && near(y); i++) y += 80;
    const made = addNode(graph, type, at.x, y);
    if (!made) return;
    change((d) => setGraph(d, made.graph));
    setSelected(new Set([nodeKey(made.id)]));
  };

  const copy = () => {
    const made = copyNodes(graph, chosenIds());
    if (!made) return;
    clip.current = made;
    void navigator.clipboard?.writeText(JSON.stringify(made)).catch(() => undefined);
    setProblem(null);
  };
  const paste = async () => {
    let source = clip.current;
    if (!source) {
      try {
        source = readClip((await navigator.clipboard?.readText()) ?? "");
      } catch {
        source = null;
      }
    }
    if (!source) return setProblem("Nothing to paste: copy nodes first.");
    const pasted = pasteNodes(doc.scene, source, 40, 40);
    change((d) => setGraph(d, pasted.graph));
    setSelected(new Set(pasted.ids.map(nodeKey)));
  };
  const tidy = () => {
    if (!graph) return;
    const boxes = view.nodes
      .filter((n) => n.kind === "node")
      .map((n) => {
        const measured = rf.getNode(n.key)?.measured;
        return { id: n.id, x: n.x, y: n.y, width: measured?.width ?? 200, height: measured?.height ?? 120 };
      });
    const places = arrange(
      boxes,
      graph.edges.map((e) => ({ from: e.from.split(".")[0], to: e.to.split(".")[0] })),
    );
    change((d) => setGraph(d, moveNodes(d.scene.graph!, places)));
    requestAnimationFrame(() => void rf.fitView({ padding: 0.15, maxZoom: 1 }));
  };

  const onKeyDown = (e: React.KeyboardEvent) => {
    if (!(e.ctrlKey || e.metaKey) || (e.target as HTMLElement).closest("input, textarea, select, [role=combobox]")) return;
    if (e.key === "c") {
      e.preventDefault();
      copy();
    } else if (e.key === "v") {
      e.preventDefault();
      void paste();
    }
  };

  const focused = selected.size === 1 ? (view.nodes.find((n) => n.key === [...selected][0]) ?? null) : null;
  const groups = useMemo(() => {
    const out = new Map<string, typeof NODES[number][]>();
    for (const n of NODES) if (n.group !== "output") out.set(n.group, [...(out.get(n.group) ?? []), n]);
    return [...out.entries()];
  }, []);

  return (
    <div className="grid gap-3" onKeyDown={onKeyDown}>
      <div className="flex flex-wrap items-center gap-2">
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <Button type="button" size="sm" variant="outline" disabled={!canAddNode(graph)} data-testid="viz-add-node">
              <Plus className="size-4" aria-hidden />
              Add a node
            </Button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="start" className="max-h-96 overflow-y-auto">
            {groups.map(([group, list], i) => (
              <DropdownMenuGroup key={group}>
                {i > 0 && <DropdownMenuSeparator />}
                <DropdownMenuLabel>{GROUP_WORDS[group] ?? group}</DropdownMenuLabel>
                {list.map((n) => (
                  <DropdownMenuItem key={n.type} onSelect={() => add(n.type)}>
                    {n.label}
                  </DropdownMenuItem>
                ))}
              </DropdownMenuGroup>
            ))}
          </DropdownMenuContent>
        </DropdownMenu>
        <Button type="button" size="sm" variant="ghost" onClick={tidy} disabled={!graph?.nodes.length}>
          <LayoutGrid className="size-4" aria-hidden />
          Arrange
        </Button>
        <Button type="button" size="sm" variant="ghost" onClick={copy} disabled={chosenIds().length === 0}>
          <Copy className="size-4" aria-hidden />
          Copy
        </Button>
        <Button type="button" size="sm" variant="ghost" onClick={() => void paste()}>
          <ClipboardPaste className="size-4" aria-hidden />
          Paste
        </Button>
        <Button type="button" size="sm" variant="ghost" disabled={chosenIds().length === 0} onClick={() => change((d) => setGraph(d, removeNodes(d.scene.graph, chosenIds())))}>
          <Trash2 className="size-4" aria-hidden />
          Delete
        </Button>
        <span className="ml-auto text-xs text-muted-foreground tabular-nums" data-testid="viz-graph-limits">
          {realNodes} of {LIMITS.nodes} nodes · {graph?.edges.length ?? 0} of {LIMITS.edges} wires
        </span>
      </div>
      {problemsAt(refused, "graph").length > 0 && <p className="text-[0.8rem] text-destructive">{problemsAt(refused, "graph").join(" ")}</p>}
      <div className="grid gap-4 2xl:grid-cols-[minmax(0,1fr)_18rem]">
        <div ref={wrapper} className="relative h-[32rem] overflow-hidden rounded-lg border border-border" data-testid="viz-graph-canvas">
          <Unfold.Provider value={(group) => setUnfolded((u) => new Set([...u, group]))}>
            <ReactFlow<VizNode, Wire>
              nodes={nodes}
              edges={edges}
              nodeTypes={NODE_TYPES}
              edgeTypes={EDGE_TYPES}
              onNodesChange={onNodesChange}
              onEdgesChange={onEdgesChange}
              onConnect={(c: Connection) => c.sourceHandle && c.targetHandle && connect({ node: c.source, port: c.sourceHandle }, { node: c.target, port: c.targetHandle })}
              isValidConnection={(c) => {
                const from = view.nodes.find((n) => n.key === c.source)?.outputs.find((p) => p.id === c.sourceHandle);
                const to = view.nodes.find((n) => n.key === c.target)?.inputs.find((p) => p.id === c.targetHandle);
                return Boolean(from && to && from.type === to.type);
              }}
              onConnectEnd={(_, state) => {
                if (state.isValid || !state.fromHandle || !state.toHandle) return;
                const from = view.nodes.find((n) => n.key === state.fromHandle!.nodeId)?.outputs.find((p) => p.id === state.fromHandle!.id);
                const to = view.nodes.find((n) => n.key === state.toHandle!.nodeId)?.inputs.find((p) => p.id === state.toHandle!.id);
                if (from && to) setProblem(`Not connected: ${from.label} gives ${from.type === "trigger" ? "a trigger" : from.type === "color" ? "a color" : "a number"}, ${to.label} takes ${to.type === "trigger" ? "a trigger" : to.type === "color" ? "a color" : "a number"}.`);
              }}
              fitView
              fitViewOptions={{ padding: 0.15, maxZoom: 1 }}
              onMoveStart={(event) => {
                if (event) touched.current = true;
              }}
              minZoom={0.2}
              maxZoom={2}
              nodesFocusable
              edgesFocusable
              deleteKeyCode={["Delete", "Backspace"]}
              multiSelectionKeyCode={["Shift", "Meta", "Control"]}
              elevateNodesOnSelect={false}
              style={GRAPH_THEME_VARS}
              className="touch-none"
              proOptions={{ hideAttribution: false }}
              ariaLabelConfig={{
                "node.a11yDescription.default": "Press Enter or Space to choose the node. Arrow keys move it, Delete removes it. The panel beside the canvas connects it.",
                "node.a11yDescription.keyboardDisabled": "Press Enter or Space to choose the node.",
                "edge.a11yDescription.default": "Press Enter or Space to choose the wire, then Delete to take it away.",
              }}
            >
              <Background variant={BackgroundVariant.Dots} gap={16} size={1.5} />
              <Controls showInteractive={false} position="bottom-left" />
            </ReactFlow>
          </Unfold.Provider>
        </div>
        <Panel view={view} selected={focused} onSelect={(key) => setSelected(new Set(key ? [key] : []))} onConnect={connect} problem={problem} />
      </div>
    </div>
  );
}

export default function GraphEditor() {
  return (
    <ReactFlowProvider>
      <Canvas />
    </ReactFlowProvider>
  );
}
