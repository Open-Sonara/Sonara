"use client";

import "@xyflow/react/dist/style.css";
import {
  Background,
  BackgroundVariant,
  type Connection,
  Controls,
  type EdgeChange,
  type FinalConnectionState,
  MarkerType,
  MiniMap,
  type NodeChange,
  type NodeTypes,
  ReactFlow,
  SelectionMode,
  useReactFlow,
} from "@xyflow/react";
import type { CSSProperties, DragEvent, ReactNode } from "react";
import { useEffect, useMemo, useRef } from "react";
import { type CatalogIndex, collapsedGroupOf } from "@/lib/flow/editor/graph";
import { type EditorRFEdge, type EditorRFNode, type Measured, toFlowEdges, toFlowNodes } from "@/lib/flow/editor/mapping";
import type { FlowGraph } from "@/lib/flow/types";
import { categoryStyle } from "./category";
import { CanvasContext, type CanvasContextValue } from "./editor-context";
import { FlowNodeComponent } from "./flow-node";
import { GroupNodeComponent } from "./group-node";
import { NoteNodeComponent } from "./note-node";

const NODE_TYPES: NodeTypes = { flowNode: FlowNodeComponent, flowGroup: GroupNodeComponent, flowNote: NoteNodeComponent };

export const GRID = 16;
export const NODE_DRAG_MIME = "application/x-sonara-flow-node";

/** React Flow's colours, from the theme. */
const THEME_VARS = {
  "--xy-background-color": "transparent",
  "--xy-background-pattern-dots-color": "color-mix(in oklab, var(--foreground) 22%, transparent)",
  "--xy-edge-stroke": "color-mix(in oklab, var(--foreground) 45%, transparent)",
  "--xy-edge-stroke-selected": "var(--ring)",
  "--xy-edge-stroke-width": "2",
  "--xy-connectionline-stroke": "var(--ring)",
  "--xy-connectionline-stroke-width": "2",
  "--xy-handle-background-color": "var(--card)",
  "--xy-handle-border-color": "var(--foreground)",
  "--xy-minimap-background-color": "var(--card)",
  "--xy-minimap-mask-background-color": "color-mix(in oklab, var(--background) 60%, transparent)",
  "--xy-minimap-mask-stroke-color": "var(--ring)",
  "--xy-controls-button-background-color": "var(--card)",
  "--xy-controls-button-background-color-hover": "var(--muted)",
  "--xy-controls-button-color": "var(--foreground)",
  "--xy-controls-button-color-hover": "var(--foreground)",
  "--xy-controls-button-border-color": "var(--border)",
  "--xy-controls-box-shadow": "0 1px 2px rgb(0 0 0 / 0.15)",
  "--xy-selection-background-color": "color-mix(in oklab, var(--ring) 12%, transparent)",
  "--xy-selection-border": "1px dashed var(--ring)",
  "--xy-node-boxshadow-selected": "none",
  "--xy-node-border-radius": "0.75rem",
  "--xy-attribution-background-color": "color-mix(in oklab, var(--card) 70%, transparent)",
  "--xy-resize-background-color": "var(--ring)",
} as CSSProperties;

export interface CanvasProps {
  graph: FlowGraph;
  index: CatalogIndex;
  selectedNodes: ReadonlySet<string>;
  selectedEdges: ReadonlySet<string>;
  measured: Readonly<Record<string, Measured>>;
  context: CanvasContextValue;
  readOnly: boolean;
  snap: boolean;
  /** Dragging on the empty canvas draws a selection box instead of panning (middle/right button still pans). */
  boxSelect: boolean;
  showMinimap: boolean;
  onNodesChange: (changes: NodeChange<EditorRFNode>[]) => void;
  onEdgesChange: (changes: EdgeChange<EditorRFEdge>[]) => void;
  onConnect: (connection: Connection) => void;
  isValidConnection: (connection: Connection | EditorRFEdge) => boolean;
  onConnectEnd: (state: FinalConnectionState) => void;
  onDropNodeType: (type: string, clientX: number, clientY: number) => void;
  onPaneClick: () => void;
  onNodeDoubleClick: (rfNodeId: string) => void;
  children?: ReactNode;
}

/** The infinite canvas: zoom and pan, minimap, snap-to-grid, drop target for the palette. */
export function Canvas(props: CanvasProps) {
  const { graph, index, selectedNodes, selectedEdges, measured, context, readOnly } = props;
  const titles = useMemo(() => new Map(graph.nodes.map((n) => [n.id, n.label?.trim() || index.get(n.type)?.label || n.type])), [graph.nodes, index]);
  const nodes = useMemo(() => {
    const list = toFlowNodes(graph, { selectedNodes, selectedEdges, measured });
    for (const n of list) if (n.type === "flowNode") n.ariaLabel = `Step: ${titles.get(n.id) ?? n.id}`;
    return list;
  }, [graph, selectedNodes, selectedEdges, measured, titles]);
  const edges = useMemo(() => {
    const byId = new Map(graph.edges.map((e) => [e.id, e]));
    return toFlowEdges(graph, { selectedEdges }).map((e) => {
      const edge = byId.get(e.id);
      return {
        ...e,
        markerEnd: { type: MarkerType.ArrowClosed, width: 16, height: 16 },
        ariaLabel: `Connection from ${titles.get(edge?.source ?? "") ?? "step"} to ${titles.get(edge?.target ?? "") ?? "step"}`,
        style:
          e.data?.sourcePort === "error"
            ? { stroke: "var(--destructive)", strokeDasharray: "6 4" }
            : e.data?.rerouted
              ? { strokeDasharray: "2 4" }
              : undefined,
      };
    });
  }, [graph, selectedEdges, titles]);

  // Fit the workflow once the nodes are measured, and again whenever the canvas changes size (side panels opening,
  // full screen) until the person pans or zooms themselves.
  // React Flow reports node sizes one node at a time; fit once every visible step has one.
  const initialized = useMemo(() => graph.nodes.length > 0 && graph.nodes.every((n) => measured[n.id] || collapsedGroupOf(graph, n)), [graph, measured]);
  const rf = useReactFlow();
  const wrapperRef = useRef<HTMLDivElement>(null);
  const userMoved = useRef(false);
  const ready = useRef(false);
  useEffect(() => {
    if (!initialized || ready.current) return;
    ready.current = true;
    requestAnimationFrame(() => void rf.fitView({ padding: 0.2, maxZoom: 1 }));
  }, [initialized, rf]);
  useEffect(() => {
    const el = wrapperRef.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    let frame = 0;
    const observer = new ResizeObserver(() => {
      if (userMoved.current || !ready.current) return;
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(() => void rf.fitView({ padding: 0.2, maxZoom: 1 }));
    });
    observer.observe(el);
    return () => {
      observer.disconnect();
      cancelAnimationFrame(frame);
    };
  }, [rf]);

  const onDragOver = (event: DragEvent) => {
    if (readOnly || !event.dataTransfer.types.includes(NODE_DRAG_MIME)) return;
    event.preventDefault();
    event.dataTransfer.dropEffect = "copy";
  };
  const onDrop = (event: DragEvent) => {
    const type = event.dataTransfer.getData(NODE_DRAG_MIME);
    if (readOnly || !type) return;
    event.preventDefault();
    props.onDropNodeType(type, event.clientX, event.clientY);
  };

  return (
    <CanvasContext.Provider value={context}>
      <div ref={wrapperRef} className="absolute inset-0">
        <ReactFlow<EditorRFNode, EditorRFEdge>
          nodes={nodes}
          edges={edges}
          nodeTypes={NODE_TYPES}
          onNodesChange={props.onNodesChange}
          onEdgesChange={props.onEdgesChange}
          onConnect={props.onConnect}
          isValidConnection={props.isValidConnection}
          onConnectEnd={(_, state) => props.onConnectEnd(state)}
          onPaneClick={props.onPaneClick}
          onMoveStart={(event) => {
            if (event) userMoved.current = true;
          }}
          onNodeDoubleClick={(_, node) => props.onNodeDoubleClick(node.id)}
          onDragOver={onDragOver}
          onDrop={onDrop}
          nodesDraggable={!readOnly}
          nodesConnectable={!readOnly}
          elementsSelectable
          nodesFocusable
          edgesFocusable
          deleteKeyCode={null}
          selectionKeyCode="Shift"
          multiSelectionKeyCode={["Shift", "Meta", "Control"]}
          selectionOnDrag={props.boxSelect}
          panOnDrag={props.boxSelect ? [1, 2] : true}
          selectionMode={SelectionMode.Partial}
          elevateNodesOnSelect={false}
          snapToGrid={props.snap}
          snapGrid={[GRID, GRID]}
          minZoom={0.15}
          maxZoom={2}
          style={THEME_VARS}
          className="touch-none"
          data-arrow-nav=""
          ariaLabelConfig={{
            "node.a11yDescription.default": "Press Enter or Space to select the step. Use the arrow keys to move it, Delete to remove it, and Escape to cancel.",
            "node.a11yDescription.keyboardDisabled": "Press Enter or Space to select the step.",
            "edge.a11yDescription.default": "Press Enter or Space to select the connection, then Delete to remove it.",
          }}
        >
          <Background variant={BackgroundVariant.Dots} gap={GRID} size={1.5} />
          <Controls showInteractive={false} position="bottom-left" />
          {props.showMinimap && (
            <MiniMap<EditorRFNode>
              pannable
              zoomable
              position="bottom-right"
              ariaLabel="Overview of the workflow"
              nodeColor={(n) => (n.type === "flowNode" ? categoryStyle(n.data.type, index.get(n.data.type)).minimap : n.type === "flowNote" ? "var(--warning)" : "transparent")}
              nodeStrokeColor={(n) => (n.type === "flowGroup" ? "var(--muted-foreground)" : "transparent")}
              nodeBorderRadius={6}
              style={{ width: 160, height: 110 }}
            />
          )}
          {props.children}
        </ReactFlow>
      </div>
    </CanvasContext.Provider>
  );
}
