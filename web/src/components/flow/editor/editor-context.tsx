"use client";

import { createContext, useContext } from "react";
import type { CatalogIndex } from "@/lib/flow/editor/graph";
import type { EntityLookup } from "@/lib/flow/editor/summary";
import type { FlowCatalogField, FlowEdge, FlowGraph, FlowNodeResult, FlowProblem, FlowStep } from "@/lib/flow/types";

export interface NodeProblems {
  errors: FlowProblem[];
  warnings: FlowProblem[];
}

export interface TestOverlay {
  /** The node's last step in the test run. */
  step: FlowStep;
  /** Steps for this node (more than one inside For Each). */
  count: number;
}

export interface CanvasActions {
  /** The current graph, read when a menu opens (not during render). */
  getGraph: () => FlowGraph;
  configure: (nodeId: string) => void;
  connect: (source: string, sourcePort: string, target: string, targetPort: string) => void;
  disconnect: (edgeId: string) => void;
  deleteNode: (nodeId: string) => void;
  toggleGroup: (groupId: string) => void;
  renameGroup: (groupId: string, label: string) => void;
  editNote: (noteId: string, text: string) => void;
}

/**
 * What canvas node components need besides their own data. It changes when validation, results or edges change, not
 * while nodes are dragged, so dragging doesn't re-render every node.
 */
export interface CanvasContextValue {
  index: CatalogIndex;
  edges: FlowEdge[];
  problems: ReadonlyMap<string, NodeProblems>;
  results: Readonly<Record<string, FlowNodeResult>>;
  test: ReadonlyMap<string, TestOverlay> | null;
  fields: FlowCatalogField[];
  lookup: EntityLookup;
  readOnly: boolean;
  actions: CanvasActions;
}

export const CanvasContext = createContext<CanvasContextValue | null>(null);

export function useCanvasContext(): CanvasContextValue {
  const value = useContext(CanvasContext);
  if (!value) throw new Error("useCanvasContext must be used inside the flow editor");
  return value;
}
