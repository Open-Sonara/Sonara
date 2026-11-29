"use client";

import { useCallback, useReducer } from "react";
import type { FlowGraph } from "@/lib/flow/types";
import { type Selection, takenIds } from "@/lib/flow/editor/graph";
import { type History, canRedo, canUndo, commit, createHistory, redo, replacePresent, undo } from "@/lib/flow/editor/history";
import { fromSelection, parseRfId, rfId } from "@/lib/flow/editor/mapping";

/**
 * The editor's state: the draft graph with its undo history, and what's selected (React Flow ids: node ids as they
 * are, `group:<id>` and `note:<id>`). Every graph change goes through `apply`, which hands the function the current
 * graph, so event handlers never work on a stale copy.
 */
export interface EditorState {
  history: History<FlowGraph>;
  selectedNodes: ReadonlySet<string>;
  selectedEdges: ReadonlySet<string>;
}

export type GraphUpdate = (graph: FlowGraph, selection: { nodes: ReadonlySet<string>; edges: ReadonlySet<string> }) => FlowGraph | { graph: FlowGraph; select?: Selection };

export interface ApplyOptions {
  /** `commit` adds an undo step (merged with the previous one for the same `key`); `replace` changes the present only. */
  mode?: "commit" | "replace";
  key?: string;
}

type Action =
  | { type: "apply"; update: GraphUpdate; mode: "commit" | "replace"; key?: string; now: number }
  | { type: "undo" }
  | { type: "redo" }
  | { type: "reset"; graph: FlowGraph }
  | { type: "select"; nodes: ReadonlySet<string>; edges: ReadonlySet<string> }
  | { type: "selectChanges"; nodes: { id: string; selected: boolean }[]; edges: { id: string; selected: boolean }[] };

/** Drops selected ids that no longer exist (after delete, undo…). */
function prune(state: EditorState, graph: FlowGraph): EditorState {
  const ids = takenIds(graph);
  const nodes = [...state.selectedNodes].filter((id) => ids.has(parseRfId(id).id));
  const edges = [...state.selectedEdges].filter((id) => ids.has(id));
  if (nodes.length === state.selectedNodes.size && edges.length === state.selectedEdges.size) return state;
  return { ...state, selectedNodes: new Set(nodes), selectedEdges: new Set(edges) };
}

function reducer(state: EditorState, action: Action): EditorState {
  switch (action.type) {
    case "apply": {
      const result = action.update(state.history.present, { nodes: state.selectedNodes, edges: state.selectedEdges });
      const { graph, select } = "schema" in result ? { graph: result, select: undefined } : result;
      const history = action.mode === "replace" ? replacePresent(state.history, graph) : commit(state.history, graph, { key: action.key, now: action.now });
      let next: EditorState = history === state.history ? state : { ...state, history };
      if (select) {
        const s = fromSelection(select);
        next = { ...next, selectedNodes: s.nodes, selectedEdges: s.edges };
      }
      return prune(next, graph);
    }
    case "undo":
    case "redo": {
      const history = action.type === "undo" ? undo(state.history) : redo(state.history);
      return history === state.history ? state : prune({ ...state, history }, history.present);
    }
    case "reset":
      return { history: createHistory(action.graph), selectedNodes: new Set(), selectedEdges: new Set() };
    case "select":
      return { ...state, selectedNodes: action.nodes, selectedEdges: action.edges };
    case "selectChanges": {
      if (action.nodes.length === 0 && action.edges.length === 0) return state;
      const nodes = new Set(state.selectedNodes);
      for (const c of action.nodes) {
        if (c.selected) nodes.add(c.id);
        else nodes.delete(c.id);
      }
      const edges = new Set(state.selectedEdges);
      for (const c of action.edges) {
        if (c.selected) edges.add(c.id);
        else edges.delete(c.id);
      }
      return { ...state, selectedNodes: nodes, selectedEdges: edges };
    }
  }
}

export function useEditorState(initial: FlowGraph) {
  const [state, dispatch] = useReducer(reducer, initial, (graph): EditorState => ({ history: createHistory(graph), selectedNodes: new Set(), selectedEdges: new Set() }));

  const apply = useCallback((update: GraphUpdate, options: ApplyOptions = {}) => {
    dispatch({ type: "apply", update, mode: options.mode ?? "commit", key: options.key, now: Date.now() });
  }, []);
  const doUndo = useCallback(() => dispatch({ type: "undo" }), []);
  const doRedo = useCallback(() => dispatch({ type: "redo" }), []);
  const reset = useCallback((graph: FlowGraph) => dispatch({ type: "reset", graph }), []);
  const select = useCallback((s: Selection) => {
    const { nodes, edges } = fromSelection(s);
    dispatch({ type: "select", nodes, edges });
  }, []);
  const selectOnly = useCallback((kind: "node" | "group" | "note", id: string) => dispatch({ type: "select", nodes: new Set([rfId(kind, id)]), edges: new Set() }), []);
  const clearSelection = useCallback(() => dispatch({ type: "select", nodes: new Set(), edges: new Set() }), []);
  const applySelectChanges = useCallback(
    (nodes: { id: string; selected: boolean }[], edges: { id: string; selected: boolean }[]) => dispatch({ type: "selectChanges", nodes, edges }),
    [],
  );

  return {
    graph: state.history.present,
    history: state.history,
    canUndo: canUndo(state.history),
    canRedo: canRedo(state.history),
    selectedNodes: state.selectedNodes,
    selectedEdges: state.selectedEdges,
    apply,
    undo: doUndo,
    redo: doRedo,
    reset,
    select,
    selectOnly,
    clearSelection,
    applySelectChanges,
  };
}
