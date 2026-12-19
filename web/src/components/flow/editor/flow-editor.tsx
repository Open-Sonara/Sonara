"use client";

import { type Connection, type EdgeChange, type FinalConnectionState, type NodeChange, Panel, ReactFlowProvider, useReactFlow, useStoreApi } from "@xyflow/react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useRouter } from "next/navigation";
import { CircleAlert, Settings2, Trash2 } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { FlowVersionsDialog } from "@/components/vault/recovery/flow-versions";
import { useVaultAccess } from "@/components/vault/recovery/shared";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { type FlowTestRequest, flowApi, flowKeys } from "@/lib/flow/api";
import { canManageFlow } from "@/lib/flow/flow-access";
import { copySelection, parseClipboard, pastePayload, payloadOrigin, serializeClipboard, type ClipboardPayload } from "@/lib/flow/editor/clipboard";
import {
  DEFAULT_NODE_SIZE,
  type Selection,
  addEdge,
  checkConnection,
  createIdFactory,
  createNode,
  deleteSelection,
  indexCatalog,
  nodeTitle,
  normalizeGraph,
  selectAll,
  takenIds,
  ungroup,
  updateGroup,
  updateNode,
  updateNodeConfig,
  updateNote,
  wrapInGroup,
  regroupAfterMove,
  collapsedGroupOf,
} from "@/lib/flow/editor/graph";
import { conditionPickerTypes } from "@/lib/flow/editor/fields";
import { autoArrange } from "@/lib/flow/editor/layout";
import { type EditorRFEdge, type EditorRFNode, type Measured, applyPositions, applyResize, parseRfId, toSelection } from "@/lib/flow/editor/mapping";
import { readRule, ruleToGraph, type RuleModel } from "@/lib/flow/editor/rule";
import { matchShortcut } from "@/lib/flow/editor/shortcuts";
import type { EntityLookup } from "@/lib/flow/editor/summary";
import { availableVariables } from "@/lib/flow/editor/variables";
import { type NumberSource, reportVariables, sourcesIn, withReportVariables } from "@/lib/insights/w4/flow";
import { useNumberParts } from "@/lib/insights/w4/use-flow";
import type { FlowCatalog, FlowExecution, FlowProblem, FlowValidation, FlowVariable, FlowWebhookToken, FlowWorkflow } from "@/lib/flow/types";
import { isTypingTarget } from "@/lib/player/shortcuts";
import { cn } from "@/lib/utils";
import { safeStorage } from "@/lib/utils/safe-storage";
import { useMediaQuery } from "@/lib/utils/use-media-query";
import { Canvas, GRID } from "./canvas";
import { CanvasToolbar } from "./canvas-toolbar";
import { ConfigPanel, type ConfigActions } from "./config-panel";
import type { CanvasContextValue, NodeProblems, TestOverlay } from "./editor-context";
import { useEntityLists } from "./entity-picker";
import { EditorToolbar } from "./editor-toolbar";
import { Palette } from "./palette";
import { RuleBuilderForm, ruleProblems } from "./rule-builder";
import { ShortcutsDialog } from "./shortcuts-dialog";
import { FINISHED_STATES, TestResults, TestRunDialog } from "./test-run";
import { useAutosave } from "./use-autosave";
import { useEditorState } from "./use-editor-state";
import { VariablesEditor } from "./variables-editor";
import { WarningsPanel, mergeWarnings } from "./warnings-panel";
import { WebhookTokensDialog } from "./webhook-tokens";

const SNAP_KEY = "sonara.flow.snap";
const NOTE_SIZE = { w: 240, h: 120 };

/** Problems from a failed publish (422): `details.errors`, or `details.validation.errors`. */
function problemsFromError(error: unknown): FlowProblem[] | null {
  if (!isApiError(error) || !error.details) return null;
  const d = error.details as { errors?: unknown; validation?: { errors?: unknown } };
  const list = Array.isArray(d.errors) ? d.errors : Array.isArray(d.validation?.errors) ? d.validation.errors : null;
  if (!list) return null;
  return list.filter((p): p is FlowProblem => Boolean(p) && typeof (p as FlowProblem).message === "string");
}

function editorFocusGuard(target: EventTarget | null): boolean {
  const el = target as Element | null;
  return Boolean(el?.closest?.("[role='menu'], [role='dialog'], [role='alertdialog'], [role='listbox'], [role='combobox']"));
}

/** `/flow/[id]`: loads the workflow and the node catalogue, then the editor. */
export function FlowEditorPage({ id }: { id: string }) {
  const workflow = useQuery({ queryKey: flowKeys.workflow(id), queryFn: () => flowApi.get(id), refetchOnWindowFocus: false, retry: (n, e) => !(isApiError(e) && e.status === 404) && n < 2 });
  const catalog = useQuery({ queryKey: flowKeys.catalog, queryFn: flowApi.catalog, staleTime: 5 * 60_000 });
  if (workflow.error) {
    const missing = isApiError(workflow.error) && (workflow.error.status === 404 || workflow.error.status === 403);
    return <ErrorState error={workflow.error} title={missing ? "This workflow doesn’t exist, or you can’t open it" : "Couldn’t load the workflow"} onRetry={missing ? undefined : () => void workflow.refetch()} />;
  }
  if (catalog.error) return <ErrorState error={catalog.error} title="Couldn’t load the list of steps" onRetry={() => void catalog.refetch()} />;
  if (!workflow.data || !catalog.data) {
    return (
      <div role="status" aria-live="polite" className="grid gap-3">
        <span className="sr-only">Loading the workflow</span>
        <Skeleton className="h-10 w-full rounded-xl" />
        <Skeleton className="h-[60dvh] w-full rounded-xl" />
      </div>
    );
  }
  return (
    <ReactFlowProvider>
      <FlowEditor key={id} workflow={workflow.data} catalog={catalog.data} />
    </ReactFlowProvider>
  );
}

export function FlowEditor({ workflow, catalog }: { workflow: FlowWorkflow; catalog: FlowCatalog }) {
  const id = workflow.id;
  const router = useRouter();
  const queryClient = useQueryClient();
  const rf = useReactFlow<EditorRFNode, EditorRFEdge>();
  const user = useCurrentUser();
  const readOnly = !workflow.can_edit;
  // Turning on and off, and webhook addresses, are for the owner and Flow administrators (the server checks too).
  const canAdminister = canManageFlow(user) || (workflow.scope !== "system" && workflow.owner?.id === user.id);
  const wide = useMediaQuery("(min-width: 1024px)");
  const [initial] = useState(() => ({ graph: normalizeGraph(workflow.draft), revision: workflow.draft_revision }));
  const editor = useEditorState(initial.graph);
  const { graph, apply } = editor;
  // A box selection leaves React Flow showing a draggable frame around the selected nodes; it must go when the
  // editor changes the selection itself (paste, group, select all…), or it would keep dragging the old selection.
  const storeApi = useStoreApi<EditorRFNode, EditorRFEdge>();
  const dropBox = useCallback(() => storeApi.setState({ nodesSelectionActive: false }), [storeApi]);
  const applySelecting = useCallback<typeof apply>(
    (update, options) => {
      dropBox();
      apply(update, options);
    },
    [apply, dropBox],
  );
  const { select: setSelection, selectOnly: setOnly, clearSelection: clearAll, undo, redo, reset, applySelectChanges } = editor;
  const select = useCallback(
    (s: Selection) => {
      dropBox();
      setSelection(s);
    },
    [dropBox, setSelection],
  );
  const selectOnly = useCallback(
    (kind: "node" | "group" | "note", nodeId: string) => {
      dropBox();
      setOnly(kind, nodeId);
    },
    [dropBox, setOnly],
  );
  const clearSelection = useCallback(() => {
    dropBox();
    clearAll();
  }, [clearAll, dropBox]);
  const index = useMemo(() => indexCatalog(catalog), [catalog]);

  const [measured, setMeasured] = useState<Record<string, Measured>>({});
  const [validation, setValidation] = useState<FlowValidation | null>(null);
  const [labels, setLabels] = useState<Record<string, string>>({});
  const [paletteOpen, setPaletteOpen] = useState(() => initial.graph.nodes.length === 0);
  const [tab, setTab] = useState<"step" | "variables" | "problems">("step");
  const [sheet, setSheet] = useState<"palette" | "panel" | null>(null);
  const [snap, setSnap] = useState(() => safeStorage.getItem(SNAP_KEY) !== "off");
  const [boxSelect, setBoxSelect] = useState(false);
  const [fullscreen, setFullscreen] = useState(false);
  const [shortcutsOpen, setShortcutsOpen] = useState(false);
  // Sonara Vault: published versions (compare, restore into the draft) need `vault.use`.
  const vault = useVaultAccess();
  const [versionsOpen, setVersionsOpen] = useState(false);
  const [testOpen, setTestOpen] = useState(false);
  const [testRun, setTestRun] = useState<FlowExecution | null>(null);
  const [ruleDraft, setRuleDraft] = useState<RuleModel | null>(null);
  const [ruleErrors, setRuleErrors] = useState(false);
  const [publishing, setPublishing] = useState(false);
  const [tokens, setTokens] = useState<FlowWebhookToken[]>([]);

  const rootRef = useRef<HTMLDivElement>(null);
  const canvasRef = useRef<HTMLDivElement>(null);
  const searchRef = useRef<HTMLInputElement>(null);
  const graphRef = useRef(graph);
  const measuredRef = useRef(measured);
  const selectionRef = useRef<Selection>({ nodes: [], edges: [], groups: [], notes: [] });
  const dragging = useRef(false);
  const resizing = useRef(false);
  const pointerInside = useRef(false);
  const memoryClipboard = useRef<string | null>(null);
  const pasteCount = useRef<{ text: string; count: number }>({ text: "", count: 0 });

  const selection = useMemo(() => toSelection(editor.selectedNodes, editor.selectedEdges), [editor.selectedNodes, editor.selectedEdges]);
  useEffect(() => {
    graphRef.current = graph;
    measuredRef.current = measured;
    selectionRef.current = selection;
  });

  const sizeOf = useCallback((nodeId: string) => {
    const m = measuredRef.current[nodeId];
    return m ? { w: m.width, h: m.height } : DEFAULT_NODE_SIZE;
  }, []);

  // --- server state ----------------------------------------------------------------------------------------------

  const initialValidation = useQuery({
    queryKey: [...flowKeys.workflow(id), "initial-validation"],
    queryFn: () => flowApi.validate(id, initial.graph),
    enabled: !readOnly,
    staleTime: Infinity,
    retry: false,
  });
  const lastResults = useQuery({ queryKey: flowKeys.lastResults(id), queryFn: () => flowApi.lastResults(id), refetchInterval: 60_000, retry: false });
  const testPoll = useQuery({
    queryKey: flowKeys.execution(testRun?.id ?? "none"),
    queryFn: () => flowApi.execution(testRun?.id as string),
    enabled: Boolean(testRun) && !FINISHED_STATES.has(testRun?.state ?? "completed"),
    refetchInterval: (q) => (q.state.data && FINISHED_STATES.has(q.state.data.state) ? false : 1000),
  });
  const testExecution = testRun ? (testPoll.data && testPoll.data.id === testRun.id ? testPoll.data : testRun) : null;
  const testPolling = Boolean(testExecution && !FINISHED_STATES.has(testExecution.state));

  const autosave = useAutosave({ workflowId: id, graph, initialRevision: initial.revision, enabled: !readOnly, onValidation: setValidation });
  const effectiveValidation = validation ?? initialValidation.data ?? null;
  // GET /workflows/{id} carries the warnings list; publishing and turning on return the workflow again.
  const warnings = useMemo(() => mergeWarnings(workflow.warnings ?? [], []), [workflow.warnings]);
  const problemCount = (effectiveValidation?.errors.length ?? 0) + (effectiveValidation?.warnings.length ?? 0) + warnings.length;

  const setWorkflow = useCallback(
    (next: FlowWorkflow) => {
      queryClient.setQueryData(flowKeys.workflow(id), next);
      void queryClient.invalidateQueries({ queryKey: flowKeys.lists });
    },
    [id, queryClient],
  );

  // Unsaved changes: warn before closing the tab and before following a link inside the app.
  const unsaved = !readOnly && (autosave.dirty || autosave.status !== "saved");
  useEffect(() => {
    if (!unsaved) return;
    const onBeforeUnload = (e: BeforeUnloadEvent) => {
      e.preventDefault();
      e.returnValue = "";
    };
    const onClick = (e: MouseEvent) => {
      const a = (e.target as HTMLElement | null)?.closest?.("a[href]") as HTMLAnchorElement | null;
      if (!a || a.target === "_blank" || e.defaultPrevented || e.metaKey || e.ctrlKey || e.shiftKey) return;
      if (new URL(a.href, window.location.href).origin !== window.location.origin) return;
      if (!window.confirm("Your latest changes to this workflow aren’t saved yet. Leave anyway?")) {
        e.preventDefault();
        e.stopPropagation();
      }
    };
    window.addEventListener("beforeunload", onBeforeUnload);
    document.addEventListener("click", onClick, true);
    return () => {
      window.removeEventListener("beforeunload", onBeforeUnload);
      document.removeEventListener("click", onClick, true);
    };
  }, [unsaved]);

  // --- derived display data --------------------------------------------------------------------------------------

  const problems = useMemo(() => {
    const map = new Map<string, NodeProblems>();
    const add = (p: FlowProblem, kind: "errors" | "warnings") => {
      if (!p.node_id) return;
      const entry = map.get(p.node_id) ?? { errors: [], warnings: [] };
      entry[kind].push(p);
      map.set(p.node_id, entry);
    };
    for (const p of effectiveValidation?.errors ?? []) add(p, "errors");
    for (const p of effectiveValidation?.warnings ?? []) add(p, "warnings");
    return map;
  }, [effectiveValidation]);

  const test = useMemo(() => {
    if (!testExecution) return null;
    const map = new Map<string, TestOverlay>();
    const sorted = [...testExecution.steps].sort((a, b) => (a.started_at ?? "").localeCompare(b.started_at ?? ""));
    for (const step of sorted) map.set(step.node_id, { step, count: (map.get(step.node_id)?.count ?? 0) + 1 });
    return map;
  }, [testExecution]);

  const need = useMemo(() => {
    const types = new Set<string>();
    for (const n of graph.nodes) for (const f of index.get(n.type)?.fields ?? []) types.add(f.type);
    // Conditions can pick items too (fields whose values name playlists, library folders…).
    if (types.has("condition")) for (const t of conditionPickerTypes(catalog)) types.add(t);
    return types;
  }, [catalog, graph.nodes, index]);
  const lists = useEntityLists(need, catalog, id);
  const lookup: EntityLookup = useCallback((type, value) => labels[value] ?? lists.options[type]?.find((o) => o.value === value)?.label, [labels, lists]);
  const onLabel = useCallback((value: string, name: string) => setLabels((l) => (l[value] === name ? l : { ...l, [value]: name })), []);
  // The reports and dashboards its steps make numbers of; the list keeps its identity while nothing about them changes
  const sourceKey = JSON.stringify(sourcesIn(graph));
  const sources = useMemo(() => JSON.parse(sourceKey) as NumberSource[], [sourceKey]);
  const numbers = useNumberParts(sources).parts;
  const variablesFor = useCallback((nodeId: string) => withReportVariables(availableVariables(graph, index, nodeId, catalog), reportVariables(graph, index, nodeId, numbers)), [graph, index, catalog, numbers]);
  const ruleReading = useMemo(() => readRule(graph, index), [graph, index]);

  // --- graph operations ------------------------------------------------------------------------------------------

  const snapPoint = useCallback((p: { x: number; y: number }) => (snap ? { x: Math.round(p.x / GRID) * GRID, y: Math.round(p.y / GRID) * GRID } : p), [snap]);

  const viewCenter = useCallback(() => {
    const rect = canvasRef.current?.getBoundingClientRect();
    if (!rect) return { x: 0, y: 0 };
    return rf.screenToFlowPosition({ x: rect.left + rect.width / 2, y: rect.top + rect.height / 2 });
  }, [rf]);

  const addNodeAt = useCallback(
    (type: string, position: { x: number; y: number }) => {
      const nt = index.get(type);
      if (!nt || readOnly) return;
      applySelecting((g) => {
        const node = createNode(nt, snapPoint(position), createIdFactory(takenIds(g)));
        return { graph: { ...g, nodes: [...g.nodes, node] }, select: { nodes: [node.id], edges: [], groups: [], notes: [] } };
      });
    },
    [applySelecting, index, readOnly, snapPoint],
  );

  const dropNodeType = useCallback(
    (type: string, clientX: number, clientY: number) => {
      const p = rf.screenToFlowPosition({ x: clientX, y: clientY });
      addNodeAt(type, { x: p.x - DEFAULT_NODE_SIZE.w / 2, y: p.y - 24 });
    },
    [addNodeAt, rf],
  );

  const addNodeInView = useCallback(
    (type: string) => {
      const c = viewCenter();
      // A little offset per node already near the centre, so repeated adds don't stack exactly.
      const near = graphRef.current.nodes.filter((n) => Math.abs(n.position.x - c.x) < 200 && Math.abs(n.position.y - c.y) < 200).length;
      addNodeAt(type, { x: c.x - DEFAULT_NODE_SIZE.w / 2 + near * 24, y: c.y - DEFAULT_NODE_SIZE.h / 2 + near * 24 });
      setSheet(null);
    },
    [addNodeAt, viewCenter],
  );

  const addNote = useCallback(() => {
    if (readOnly) return;
    const c = viewCenter();
    applySelecting((g) => {
      const note = { id: createIdFactory(takenIds(g))("a"), text: "", position: snapPoint({ x: c.x - NOTE_SIZE.w / 2, y: c.y - NOTE_SIZE.h / 2 }), size: NOTE_SIZE };
      return { graph: { ...g, notes: [...g.notes, note] }, select: { nodes: [], edges: [], groups: [], notes: [note.id] } };
    });
  }, [applySelecting, readOnly, snapPoint, viewCenter]);

  const removeSelection = useCallback(() => {
    if (readOnly) return;
    apply((g, sel) => deleteSelection(g, toSelection(sel.nodes, sel.edges)));
  }, [apply, readOnly]);

  const pasteInto = useCallback(
    (payload: ClipboardPayload, text: string) => {
      if (readOnly) return;
      const same = pasteCount.current.text === text;
      pasteCount.current = { text, count: same ? pasteCount.current.count + 1 : 1 };
      const origin = payloadOrigin(payload);
      let offset = { x: 32 * pasteCount.current.count, y: 32 * pasteCount.current.count };
      // Paste where the person is looking when the original spot is out of view.
      const rect = canvasRef.current?.getBoundingClientRect();
      if (rect) {
        const topLeft = rf.screenToFlowPosition({ x: rect.left, y: rect.top });
        const bottomRight = rf.screenToFlowPosition({ x: rect.right, y: rect.bottom });
        const at = { x: origin.x + offset.x, y: origin.y + offset.y };
        if (at.x < topLeft.x || at.y < topLeft.y || at.x > bottomRight.x - 100 || at.y > bottomRight.y - 60) {
          const c = viewCenter();
          offset = { x: c.x - DEFAULT_NODE_SIZE.w / 2 - origin.x, y: c.y - DEFAULT_NODE_SIZE.h / 2 - origin.y };
        }
      }
      applySelecting((g) => {
        const { graph: next, selection: pasted } = pastePayload(g, payload, createIdFactory(takenIds(g)), offset);
        return { graph: next, select: pasted };
      });
    },
    [applySelecting, readOnly, rf, viewCenter],
  );

  const duplicate = useCallback(() => {
    if (readOnly) return;
    applySelecting((g, sel) => {
      const payload = copySelection(g, toSelection(sel.nodes, sel.edges));
      if (!payload) return g;
      const { graph: next, selection: pasted } = pastePayload(g, payload, createIdFactory(takenIds(g)), { x: 32, y: 32 });
      return { graph: next, select: pasted };
    });
  }, [applySelecting, readOnly]);

  const copyText = useCallback((): string | null => {
    const payload = copySelection(graphRef.current, selectionRef.current);
    if (!payload) return null;
    const text = serializeClipboard(payload);
    memoryClipboard.current = text;
    pasteCount.current = { text, count: 0 };
    return text;
  }, []);

  const copyToClipboard = useCallback(
    async (cut: boolean) => {
      const text = copyText();
      if (!text) return;
      try {
        await navigator.clipboard.writeText(text);
      } catch {
        // Kept in memory: pasting in this editor still works.
      }
      if (cut) removeSelection();
    },
    [copyText, removeSelection],
  );

  const pasteFromClipboard = useCallback(async () => {
    let text: string | null = null;
    try {
      text = await navigator.clipboard.readText();
    } catch {
      text = null;
    }
    const payload = parseClipboard(text) ?? parseClipboard(memoryClipboard.current);
    if (!payload) {
      toast.info("Nothing to paste: copy some steps first.");
      return;
    }
    pasteInto(payload, text && parseClipboard(text) ? text : (memoryClipboard.current ?? ""));
  }, [pasteInto]);

  const groupSelection = useCallback(() => {
    if (readOnly) return;
    applySelecting((g, sel) => {
      const s = toSelection(sel.nodes, sel.edges);
      if (s.nodes.length === 0) return g;
      const { graph: next, groupId } = wrapInGroup(g, s.nodes, "Group", createIdFactory(takenIds(g)), sizeOf);
      return groupId ? { graph: next, select: { nodes: [], edges: [], groups: [groupId], notes: [] } } : next;
    });
  }, [applySelecting, readOnly, sizeOf]);

  const ungroupSelection = useCallback(
    (groupId?: string) => {
      if (readOnly) return;
      applySelecting((g, sel) => {
        const s = toSelection(sel.nodes, sel.edges);
        const ids = groupId ? [groupId] : [...new Set([...s.groups, ...s.nodes.map((n) => g.nodes.find((x) => x.id === n)?.group).filter((x): x is string => Boolean(x))])];
        if (ids.length === 0) return g;
        const members = g.nodes.filter((n) => n.group && ids.includes(n.group)).map((n) => n.id);
        return { graph: ids.reduce((acc, gid) => ungroup(acc, gid), g), select: { nodes: members, edges: [], groups: [], notes: [] } };
      });
    },
    [applySelecting, readOnly],
  );

  const fitView = useCallback(() => void rf.fitView({ padding: 0.2, duration: 250, maxZoom: 1 }), [rf]);

  const arrange = useCallback(() => {
    if (readOnly) return;
    apply((g) => autoArrange(g, sizeOf));
    requestAnimationFrame(() => fitView());
  }, [apply, fitView, readOnly, sizeOf]);

  const connect = useCallback(
    (source: string, sourcePort: string, target: string, targetPort: string) => {
      if (readOnly) return;
      const request = { source, sourcePort, target, targetPort };
      const check = checkConnection(graphRef.current, index, request);
      if (!check.ok) {
        toast.error(check.reason);
        return;
      }
      apply((g) => (checkConnection(g, index, request).ok ? addEdge(g, request, createIdFactory(takenIds(g))) : g));
    },
    [apply, index, readOnly],
  );

  const showNode = useCallback(
    (nodeId: string) => {
      const node = graphRef.current.nodes.find((n) => n.id === nodeId);
      if (!node) return;
      const hidden = collapsedGroupOf(graphRef.current, node);
      if (hidden) apply((g) => updateGroup(g, hidden.id, { collapsed: false }));
      selectOnly("node", nodeId);
      setTab("step");
      if (!wide) setSheet("panel");
      requestAnimationFrame(() => void rf.fitView({ nodes: [{ id: nodeId }], duration: 250, maxZoom: 1.1, padding: 0.6 }));
    },
    [apply, rf, selectOnly, wide],
  );

  const toggleFullscreen = useCallback(async () => {
    if (!fullscreen) {
      setFullscreen(true);
      try {
        if (document.documentElement.requestFullscreen && !document.fullscreenElement) await document.documentElement.requestFullscreen();
      } catch {
        // No Fullscreen API (or refused): the editor still fills the window.
      }
    } else {
      setFullscreen(false);
      if (document.fullscreenElement) await document.exitFullscreen().catch(() => undefined);
    }
    requestAnimationFrame(() => fitView());
  }, [fitView, fullscreen]);

  useEffect(() => {
    const onChange = () => {
      if (!document.fullscreenElement) setFullscreen(false);
    };
    document.addEventListener("fullscreenchange", onChange);
    return () => {
      document.removeEventListener("fullscreenchange", onChange);
      if (document.fullscreenElement) void document.exitFullscreen().catch(() => undefined);
    };
  }, []);

  const toggleSnap = useCallback(() => {
    setSnap((s) => {
      safeStorage.setItem(SNAP_KEY, s ? "off" : "on");
      return !s;
    });
  }, []);

  const focusSearch = useCallback(() => {
    if (wide) {
      setPaletteOpen(true);
      requestAnimationFrame(() => searchRef.current?.focus());
    } else setSheet("palette");
  }, [wide]);

  // --- React Flow events -----------------------------------------------------------------------------------------

  const onNodesChange = useCallback(
    (changes: NodeChange<EditorRFNode>[]) => {
      const selects: { id: string; selected: boolean }[] = [];
      const positions: { id: string; position: { x: number; y: number }; dragging?: boolean }[] = [];
      const resizes = new Map<string, { width: number; height: number; resizing?: boolean }>();
      const measures: Record<string, Measured> = {};
      for (const c of changes) {
        if (c.type === "select") selects.push({ id: c.id, selected: c.selected });
        else if (c.type === "position" && c.position) positions.push({ id: c.id, position: c.position, dragging: c.dragging });
        else if (c.type === "dimensions" && c.dimensions) {
          if (c.resizing !== undefined || c.setAttributes) resizes.set(c.id, { ...c.dimensions, resizing: c.resizing });
          else measures[c.id] = { width: c.dimensions.width, height: c.dimensions.height };
        }
      }
      if (selects.length > 0) applySelectChanges(selects, []);
      if (Object.keys(measures).length > 0) {
        setMeasured((prev) => {
          let changed = false;
          const next = { ...prev };
          for (const [nid, m] of Object.entries(measures)) {
            if (prev[nid]?.width !== m.width || prev[nid]?.height !== m.height) {
              next[nid] = m;
              changed = true;
            }
          }
          return changed ? next : prev;
        });
      }
      if (readOnly) return;
      for (const [rid, r] of resizes) {
        const position = positions.find((p) => p.id === rid)?.position;
        const first = !resizing.current;
        resizing.current = r.resizing !== false;
        apply((g) => applyResize(g, rid, r, position), { mode: first ? "commit" : "replace" });
      }
      const moves = positions.filter((p) => !resizes.has(p.id));
      if (moves.length === 0) return;
      if (moves.some((m) => m.dragging)) {
        const first = !dragging.current;
        dragging.current = true;
        apply((g) => applyPositions(g, moves), { mode: first ? "commit" : "replace" });
      } else if (dragging.current) {
        dragging.current = false;
        const moved = moves.map((m) => parseRfId(m.id)).filter((k) => k.kind === "node").map((k) => k.id);
        apply((g) => regroupAfterMove(applyPositions(g, moves), moved, sizeOf), { mode: "replace" });
      } else {
        apply((g) => applyPositions(g, moves), { key: "keyboard-move" });
      }
    },
    [apply, applySelectChanges, readOnly, sizeOf],
  );

  const onEdgesChange = useCallback(
    (changes: EdgeChange<EditorRFEdge>[]) => {
      const selects = changes.flatMap((c) => (c.type === "select" ? [{ id: c.id, selected: c.selected }] : []));
      if (selects.length > 0) applySelectChanges([], selects);
    },
    [applySelectChanges],
  );

  const isValidConnection = useCallback(
    (c: Connection | EditorRFEdge) =>
      !readOnly && checkConnection(graph, index, { source: c.source, sourcePort: c.sourceHandle ?? "out", target: c.target, targetPort: c.targetHandle ?? "in" }).ok,
    [graph, index, readOnly],
  );

  const onConnect = useCallback((c: Connection) => connect(c.source, c.sourceHandle ?? "out", c.target, c.targetHandle ?? "in"), [connect]);

  const onConnectEnd = useCallback(
    (state: FinalConnectionState) => {
      if (state.isValid || !state.fromHandle || !state.toHandle || !state.fromNode || !state.toNode) return;
      const fromSource = state.fromHandle.type === "source";
      const source = fromSource ? state.fromNode.id : state.toNode.id;
      const target = fromSource ? state.toNode.id : state.fromNode.id;
      const check = checkConnection(graphRef.current, index, {
        source,
        sourcePort: (fromSource ? state.fromHandle.id : state.toHandle.id) ?? "out",
        target,
        targetPort: (fromSource ? state.toHandle.id : state.fromHandle.id) ?? "in",
      });
      if (!check.ok) toast.error(check.reason);
    },
    [index],
  );

  const onPaneClick = useCallback(() => {
    canvasRef.current?.focus({ preventScroll: true });
  }, []);

  const onNodeDoubleClick = useCallback(
    (rfNodeId: string) => {
      const { kind } = parseRfId(rfNodeId);
      if (kind === "group") return;
      setTab("step");
      if (!wide) setSheet("panel");
    },
    [wide],
  );

  // --- keyboard and clipboard ------------------------------------------------------------------------------------

  const handlers = useRef({
    shortcut: (() => {}) as (id: ReturnType<typeof matchShortcut>) => void,
    copyText,
    removeSelection,
    pasteInto,
    readOnly,
  });
  useEffect(() => {
    handlers.current = {
      copyText,
      removeSelection,
      pasteInto,
      readOnly,
      shortcut: (sid) => {
        switch (sid) {
          case "delete":
            removeSelection();
            break;
          case "undo":
            if (!readOnly) undo();
            break;
          case "redo":
            if (!readOnly) redo();
            break;
          case "duplicate":
            duplicate();
            break;
          case "selectAll":
            select(selectAll(graphRef.current));
            break;
          case "group":
            groupSelection();
            break;
          case "ungroup":
            ungroupSelection();
            break;
          case "note":
            addNote();
            break;
          case "arrange":
            arrange();
            break;
          case "fitView":
            fitView();
            break;
          case "search":
            focusSearch();
            break;
          case "fullscreen":
            void toggleFullscreen();
            break;
          case "help":
            setShortcutsOpen(true);
            break;
          case "escape":
            if (fullscreen && !document.fullscreenElement) setFullscreen(false);
            else clearSelection();
            break;
        }
      },
    };
  });

  useEffect(() => {
    const inEditor = (target: EventTarget | null) => {
      const root = rootRef.current;
      if (!root) return false;
      const active = document.activeElement;
      const focused = active ? root.contains(active) : false;
      if (!focused && !(active === document.body && pointerInside.current)) return false;
      return !isTypingTarget(target) && !editorFocusGuard(target);
    };
    const onPointerDown = (e: PointerEvent) => {
      pointerInside.current = Boolean(rootRef.current?.contains(e.target as Node));
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.defaultPrevented || !inEditor(e.target)) return;
      const active = document.activeElement as HTMLElement | null;
      // Space pans the canvas (React Flow); don't let the player take it as play/pause.
      if (e.key === " " && !active?.closest("button, a[href], [role='button'], [role='switch'], [role='checkbox'], [role='menuitem'], [role='tab']")) {
        e.preventDefault();
        return;
      }
      const sid = matchShortcut(e);
      if (!sid) return;
      // Inside a focused control, Escape and Delete belong to it.
      if ((sid === "delete" || sid === "escape") && active?.closest("button, a[href], [role='button'], [role='switch'], [role='tab']") && !active.classList.contains("react-flow__node")) return;
      e.preventDefault();
      handlers.current.shortcut(sid);
    };
    const hasTextSelection = () => Boolean(window.getSelection()?.toString());
    const onCopy = (e: ClipboardEvent) => {
      if (!inEditor(e.target) || hasTextSelection()) return;
      const text = handlers.current.copyText();
      if (!text) return;
      e.clipboardData?.setData("text/plain", text);
      e.preventDefault();
    };
    const onCut = (e: ClipboardEvent) => {
      if (!inEditor(e.target) || hasTextSelection() || handlers.current.readOnly) return;
      const text = handlers.current.copyText();
      if (!text) return;
      e.clipboardData?.setData("text/plain", text);
      e.preventDefault();
      handlers.current.removeSelection();
    };
    const onPaste = (e: ClipboardEvent) => {
      if (!inEditor(e.target) || handlers.current.readOnly) return;
      const text = e.clipboardData?.getData("text/plain") ?? "";
      const payload = parseClipboard(text);
      if (!payload) return;
      e.preventDefault();
      handlers.current.pasteInto(payload, text);
    };
    document.addEventListener("pointerdown", onPointerDown, true);
    document.addEventListener("keydown", onKeyDown);
    document.addEventListener("copy", onCopy);
    document.addEventListener("cut", onCut);
    document.addEventListener("paste", onPaste);
    return () => {
      document.removeEventListener("pointerdown", onPointerDown, true);
      document.removeEventListener("keydown", onKeyDown);
      document.removeEventListener("copy", onCopy);
      document.removeEventListener("cut", onCut);
      document.removeEventListener("paste", onPaste);
    };
  }, []);

  // --- toolbar actions -------------------------------------------------------------------------------------------

  const publish = useCallback(async () => {
    setPublishing(true);
    try {
      if (!(await autosave.flush())) {
        toast.error("The draft isn’t saved yet, so it can’t be published. Resolve the saving problem first.");
        return;
      }
      const res = await flowApi.publish(id);
      setWorkflow(res.workflow);
      toast.success(`Version ${res.version} published`);
      if (res.webhooks?.length) setTokens(res.webhooks);
    } catch (e) {
      const list = problemsFromError(e);
      if (list) {
        setValidation((v) => ({ errors: list, warnings: v?.warnings ?? effectiveValidation?.warnings ?? [] }));
        setTab("problems");
        if (!wide) setSheet("panel");
        toast.error(`Fix ${list.length === 1 ? "this problem" : `these ${list.length} problems`} before publishing.`);
      } else toast.error(errorMessage(e));
    } finally {
      setPublishing(false);
    }
  }, [autosave, effectiveValidation, id, setWorkflow, wide]);

  const regenerateWebhook = useCallback(
    async (nodeId: string) => {
      try {
        const token = await flowApi.regenerateWebhook(id, nodeId);
        setTokens([token]);
        void queryClient.invalidateQueries({ queryKey: flowKeys.workflow(id) });
      } catch (e) {
        toast.error(errorMessage(e, "Couldn’t make a new address."));
        throw e;
      }
    },
    [id, queryClient],
  );

  const nodeLabels = useMemo(() => Object.fromEntries(graph.nodes.map((n) => [n.id, nodeTitle(n, index.get(n.type))])), [graph.nodes, index]);

  const setEnabled = useCallback(
    async (enabled: boolean) => {
      try {
        setWorkflow(await flowApi.update(id, { enabled }));
        toast.success(enabled ? "Workflow turned on" : "Workflow turned off");
      } catch (e) {
        toast.error(errorMessage(e));
      }
    },
    [id, setWorkflow],
  );

  const rename = useCallback(
    async (name: string) => {
      try {
        setWorkflow(await flowApi.update(id, { name }));
      } catch (e) {
        toast.error(errorMessage(e));
        throw e;
      }
    },
    [id, setWorkflow],
  );

  const duplicateWorkflow = useCallback(async () => {
    try {
      await autosave.flush();
      const copy = await flowApi.duplicate(id);
      void queryClient.invalidateQueries({ queryKey: flowKeys.lists });
      toast.success(`Opened “${copy.name}”`);
      router.push(`/flow/${copy.id}`);
    } catch (e) {
      toast.error(errorMessage(e));
    }
  }, [autosave, id, queryClient, router]);

  const runTest = useCallback(
    async (request: FlowTestRequest) => {
      try {
        const execution = await flowApi.test(id, request);
        setTestRun(execution);
      } catch (e) {
        toast.error(errorMessage(e));
        throw e;
      }
    },
    [id],
  );

  const loadNewer = useCallback(async () => {
    try {
      const latest = await flowApi.get(id);
      const loaded = normalizeGraph(latest.draft);
      queryClient.setQueryData(flowKeys.workflow(id), latest);
      reset(loaded);
      autosave.adopt(latest, loaded);
      setValidation(null);
      toast.success("Loaded the newer version");
    } catch (e) {
      toast.error(errorMessage(e));
    }
  }, [autosave, id, queryClient, reset]);

  /** After a version was restored into the draft: load it exactly like "Load the newer version". */
  const loadRestored = useCallback(async () => {
    try {
      const latest = await flowApi.get(id);
      const loaded = normalizeGraph(latest.draft);
      queryClient.setQueryData(flowKeys.workflow(id), latest);
      reset(loaded);
      autosave.adopt(latest, loaded);
      setValidation(null);
    } catch (e) {
      toast.error(errorMessage(e, "The version was restored, but the draft couldn’t be loaded. Reload the page."));
    }
  }, [autosave, id, queryClient, reset]);

  const keepMine = useCallback(async () => {
    try {
      if (await autosave.overwrite()) toast.success("Your version was saved");
    } catch (e) {
      toast.error(errorMessage(e));
    }
  }, [autosave]);

  const openRule = useCallback(() => {
    if (ruleReading.rule) {
      setRuleDraft(ruleReading.rule);
      setRuleErrors(false);
    }
  }, [ruleReading]);

  const applyRule = useCallback(() => {
    if (!ruleDraft) return;
    if (ruleProblems(ruleDraft, index).length > 0) {
      setRuleErrors(true);
      return;
    }
    apply((g) => ruleToGraph({ ...ruleDraft, variables: g.variables }, index, createIdFactory(takenIds(g)), sizeOf));
    setRuleDraft(null);
    requestAnimationFrame(() => fitView());
  }, [apply, fitView, index, ruleDraft, sizeOf]);

  // --- panel actions ---------------------------------------------------------------------------------------------

  const configActions: ConfigActions = useMemo(
    () => ({
      updateNode: (nodeId, patch, key) => apply((g) => updateNode(g, nodeId, patch), { key }),
      setConfig: (nodeId, key, value) => apply((g) => updateNodeConfig(g, nodeId, key, value), { key: `config:${nodeId}:${key}` }),
      connect,
      disconnect: (edgeId) => apply((g) => ({ ...g, edges: g.edges.filter((e) => e.id !== edgeId) })),
      deleteSelection: removeSelection,
      duplicateSelection: duplicate,
      groupSelection,
      ungroup: (groupId) => ungroupSelection(groupId),
      updateGroup: (groupId, patch, key) => apply((g) => updateGroup(g, groupId, patch), { key }),
      updateNote: (noteId, patch, key) => apply((g) => updateNote(g, noteId, patch), { key }),
      clearSelection: () => {
        clearSelection();
        setSheet(null);
      },
      saveDescription: (description) => {
        flowApi
          .update(id, { description: description || null })
          .then(setWorkflow)
          .catch((e: unknown) => toast.error(errorMessage(e)));
      },
      regenerateWebhook: canAdminister ? regenerateWebhook : null,
    }),
    [apply, canAdminister, clearSelection, connect, duplicate, groupSelection, id, regenerateWebhook, removeSelection, setWorkflow, ungroupSelection],
  );

  const canvasContext: CanvasContextValue = useMemo(
    () => ({
      index,
      edges: graph.edges,
      problems,
      results: lastResults.data?.nodes ?? {},
      test,
      fields: catalog.fields,
      lookup,
      readOnly,
      actions: {
        getGraph: () => graphRef.current,
        configure: (nodeId) => {
          selectOnly("node", nodeId);
          setTab("step");
          if (!wide) setSheet("panel");
        },
        connect,
        disconnect: (edgeId) => apply((g) => ({ ...g, edges: g.edges.filter((e) => e.id !== edgeId) })),
        deleteNode: (nodeId) => apply((g) => deleteSelection(g, { nodes: [nodeId], edges: [], groups: [], notes: [] })),
        toggleGroup: (groupId) => apply((g) => updateGroup(g, groupId, { collapsed: !g.groups.find((x) => x.id === groupId)?.collapsed })),
        renameGroup: (groupId, label) => apply((g) => updateGroup(g, groupId, { label })),
        editNote: (noteId, text) => apply((g) => updateNote(g, noteId, { text }), { key: `note:${noteId}` }),
      },
    }),
    [apply, catalog.fields, connect, graph.edges, index, lastResults.data, lookup, problems, readOnly, selectOnly, test, wide],
  );

  const setVariables = useCallback((variables: FlowVariable[], key?: string) => apply((g) => ({ ...g, variables }), { key }), [apply]);

  // --- layout ----------------------------------------------------------------------------------------------------

  const sideTabs = (
    <Tabs value={tab} onValueChange={(v) => setTab(v as typeof tab)} className="flex min-h-0 flex-1 flex-col gap-0">
      <TabsList className="m-2 grid w-auto grid-cols-3">
        <TabsTrigger value="step">Configure</TabsTrigger>
        <TabsTrigger value="variables">Variables</TabsTrigger>
        <TabsTrigger value="problems">
          Problems
          {problemCount > 0 && <span className="ml-1 rounded-full bg-muted px-1.5 text-[0.65rem] tabular-nums">{problemCount}</span>}
        </TabsTrigger>
      </TabsList>
      <div className="scrollbar-thin min-h-0 flex-1 overflow-y-auto px-3 pb-4">
        <TabsContent value="step">
          <ConfigPanel
            graph={graph}
            index={index}
            catalog={catalog}
            workflow={workflow}
            selection={selection}
            readOnly={readOnly}
            problems={problems}
            results={lastResults.data?.nodes ?? {}}
            test={test}
            variablesFor={variablesFor}
            lists={lists}
            labels={labels}
            onLabel={onLabel}
            actions={configActions}
          />
        </TabsContent>
        <TabsContent value="variables">
          <VariablesEditor variables={graph.variables} onChange={setVariables} readOnly={readOnly} />
        </TabsContent>
        <TabsContent value="problems">
          <WarningsPanel workflow={workflow} validation={effectiveValidation} warnings={warnings} graph={graph} index={index} onShowNode={showNode} />
        </TabsContent>
      </div>
    </Tabs>
  );

  const palette = <Palette catalog={catalog} scope={workflow.scope} onAdd={addNodeInView} searchRef={searchRef} className="min-h-0 flex-1" />;
  const hasSelection = editor.selectedNodes.size + editor.selectedEdges.size > 0;

  return (
    <div
      ref={rootRef}
      className={cn("flex flex-col gap-2", fullscreen ? "fixed inset-0 z-40 bg-background p-2" : "h-[calc(100dvh-16rem)] min-h-[24rem] md:h-[calc(100dvh-11.5rem)] md:min-h-[32rem]")}
      data-testid="flow-editor"
    >
      <EditorToolbar
        workflow={workflow}
        readOnly={readOnly}
        canToggle={canAdminister}
        saveStatus={autosave.status}
        saveError={autosave.error}
        dirty={autosave.dirty}
        onRetrySave={autosave.retry}
        publishing={publishing}
        onPublish={publish}
        onEnable={setEnabled}
        onRename={rename}
        onDuplicate={duplicateWorkflow}
        onTest={() => setTestOpen(true)}
        onShowProblems={() => {
          setTab("problems");
          if (!wide) setSheet("panel");
        }}
        problemCount={problemCount}
        errorCount={effectiveValidation?.errors.length ?? 0}
        ruleReason={ruleReading.reason}
        onEditAsRule={openRule}
        onShortcuts={() => setShortcutsOpen(true)}
        onVersions={vault.use ? () => setVersionsOpen(true) : undefined}
        fullscreen={fullscreen}
        onFullscreen={() => void toggleFullscreen()}
      />

      {autosave.status === "conflict" && (
        <div role="alert" className="flex flex-wrap items-center gap-2 rounded-xl border border-warning/50 bg-warning/10 px-3 py-2 text-sm">
          <CircleAlert className="size-4 shrink-0 text-warning" aria-hidden />
          <p className="min-w-0 flex-1">This workflow was changed somewhere else (another tab or person) after you opened it, so your latest changes weren’t saved.</p>
          <Button size="sm" variant="outline" onClick={() => void loadNewer()}>
            Load the newer version
          </Button>
          <Button size="sm" onClick={() => void keepMine()}>
            Keep mine (overwrite)
          </Button>
        </div>
      )}
      {readOnly && <p className="rounded-xl border bg-muted/40 px-3 py-2 text-sm text-muted-foreground">You can look at this workflow, but not change it.</p>}

      <div className="flex min-h-0 flex-1 overflow-hidden rounded-xl border bg-card/40">
        {wide && paletteOpen && !readOnly && (
          <aside className="flex w-60 shrink-0 flex-col border-r bg-card" aria-label="Steps">
            {palette}
          </aside>
        )}
        <div className="relative flex min-w-0 flex-1 flex-col">
          <div ref={canvasRef} tabIndex={-1} className="relative min-h-0 flex-1 outline-none" aria-label="Workflow canvas" role="region">
            <Canvas
              graph={graph}
              index={index}
              selectedNodes={editor.selectedNodes}
              selectedEdges={editor.selectedEdges}
              measured={measured}
              context={canvasContext}
              readOnly={readOnly}
              snap={snap}
              boxSelect={boxSelect}
              showMinimap={wide}
              onNodesChange={onNodesChange}
              onEdgesChange={onEdgesChange}
              onConnect={onConnect}
              isValidConnection={isValidConnection}
              onConnectEnd={onConnectEnd}
              onDropNodeType={dropNodeType}
              onPaneClick={onPaneClick}
              onNodeDoubleClick={onNodeDoubleClick}
            >
              <Panel position="top-left" className="m-2!">
                <CanvasToolbar
                  readOnly={readOnly}
                  paletteOpen={wide ? paletteOpen : sheet === "palette"}
                  onTogglePalette={() => (wide ? setPaletteOpen((o) => !o) : setSheet(sheet === "palette" ? null : "palette"))}
                  canUndo={editor.canUndo}
                  canRedo={editor.canRedo}
                  onUndo={undo}
                  onRedo={redo}
                  hasSelection={hasSelection}
                  hasNodeSelection={selection.nodes.length > 0}
                  hasGroupSelection={selection.groups.length > 0 || selection.nodes.some((n) => graph.nodes.find((x) => x.id === n)?.group)}
                  onGroup={groupSelection}
                  onUngroup={() => ungroupSelection()}
                  onNote={addNote}
                  onArrange={arrange}
                  onCopy={() => void copyToClipboard(false)}
                  onCut={() => void copyToClipboard(true)}
                  onPaste={() => void pasteFromClipboard()}
                  onDuplicate={duplicate}
                  onDelete={removeSelection}
                  onSelectAll={() => select(selectAll(graph))}
                  snap={snap}
                  onToggleSnap={toggleSnap}
                  boxSelect={boxSelect}
                  onToggleBoxSelect={() => setBoxSelect((b) => !b)}
                  onFitView={fitView}
                />
              </Panel>
              {graph.nodes.length === 0 && (
                <Panel position="top-center" className="pointer-events-none mt-16!">
                  <p className="rounded-lg border bg-card/90 px-3 py-2 text-center text-sm text-muted-foreground shadow-sm">
                    {readOnly ? "This workflow has no steps." : "Start with a trigger: drag one in from the steps list, or pick it there and press Enter."}
                  </p>
                </Panel>
              )}
            </Canvas>
          </div>
          {!wide && hasSelection && (
            <div className="absolute inset-x-2 bottom-2 z-10 flex items-center gap-2 rounded-xl border bg-card p-2 shadow-lg">
              <Button size="sm" className="flex-1" onClick={() => setSheet("panel")}>
                <Settings2 aria-hidden /> Configure
              </Button>
              {!readOnly && (
                <Button size="sm" variant="destructive" onClick={removeSelection} aria-label="Delete the selection">
                  <Trash2 aria-hidden />
                </Button>
              )}
            </div>
          )}
          {testExecution && <TestResults execution={testExecution} polling={testPolling} onClose={() => setTestRun(null)} onSelectNode={showNode} />}
        </div>
        {wide && (
          <aside className="flex w-[22rem] shrink-0 flex-col border-l bg-card" aria-label="Step settings">
            {sideTabs}
          </aside>
        )}
      </div>

      {!wide && (
        <>
          <Sheet open={sheet === "palette"} onOpenChange={(o) => setSheet(o ? "palette" : null)}>
            <SheetContent side="left" className="flex w-[min(22rem,90vw)] flex-col gap-0 p-0">
              <SheetHeader className="pb-0">
                <SheetTitle>Add a step</SheetTitle>
                <SheetDescription>Press a step to add it in the middle of the canvas.</SheetDescription>
              </SheetHeader>
              {palette}
            </SheetContent>
          </Sheet>
          <Sheet open={sheet === "panel"} onOpenChange={(o) => setSheet(o ? "panel" : null)}>
            <SheetContent side="right" className="flex w-full flex-col gap-0 p-0 sm:max-w-md">
              <SheetHeader className="pb-0">
                <SheetTitle>Workflow settings</SheetTitle>
                <SheetDescription className="sr-only">Configure the selected step, the workflow’s variables, and see problems.</SheetDescription>
              </SheetHeader>
              {sideTabs}
            </SheetContent>
          </Sheet>
        </>
      )}

      <ShortcutsDialog open={shortcutsOpen} onOpenChange={setShortcutsOpen} />
      {versionsOpen && (
        <FlowVersionsDialog
          workflow={workflow}
          open={versionsOpen}
          onOpenChange={setVersionsOpen}
          readOnly={readOnly}
          beforeRestore={autosave.flush}
          onRestored={loadRestored}
        />
      )}
      <WebhookTokensDialog tokens={tokens} labels={nodeLabels} onClose={() => setTokens([])} />
      {testOpen && <TestRunDialog open={testOpen} onOpenChange={setTestOpen} graph={graph} index={index} lists={lists} labels={labels} onLabel={onLabel} onRun={runTest} />}
      <Dialog open={ruleDraft !== null} onOpenChange={(o) => !o && setRuleDraft(null)}>
        <DialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-2xl">
          <DialogHeader>
            <DialogTitle>Edit as rule</DialogTitle>
            <DialogDescription>Change the workflow with the simple form. Applying rebuilds the canvas in the same shape; you can undo it.</DialogDescription>
          </DialogHeader>
          {ruleDraft && <RuleBuilderForm catalog={catalog} rule={ruleDraft} onChange={setRuleDraft} scope={workflow.scope} workflowId={id} showErrors={ruleErrors} />}
          {ruleErrors && ruleDraft && (
            <ul className="grid gap-1 text-sm text-destructive" role="alert">
              {ruleProblems(ruleDraft, index).map((p) => (
                <li key={p}>{p}</li>
              ))}
            </ul>
          )}
          <DialogFooter>
            <Button variant="outline" onClick={() => setRuleDraft(null)}>
              Cancel
            </Button>
            <Button onClick={applyRule}>Apply</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
