"use client";

/**
 * Sonara Visualizer (Phase 44), editor: the preset editor. A live preview beside the tabs (stacked below 1024 px): Simple
 * for listeners, then Layers, React to music, Nodes, Controls and Details for authors, one click further each. Every change
 * is an undo step (Flow's history), kept in this browser after each pause, and saved only when the person says so.
 */
import { useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, Download, MoreHorizontal, Redo2, Undo2 } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useMemo, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { AlertDialog, AlertDialogCancel, AlertDialogContent, AlertDialogDescription, AlertDialogFooter, AlertDialogHeader, AlertDialogTitle } from "@/components/ui/alert-dialog";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { API_BASE } from "@/lib/api/client";
import { useAuth } from "@/lib/auth/auth-provider";
import { demoRestriction } from "@/lib/auth/demo";
import { useReducedMotion } from "@/lib/timemachine/motion";
import { cn } from "@/lib/utils";
import { useMediaQuery } from "@/lib/utils/use-media-query";
import type { SafetySettings } from "@/lib/visualizer/render/safety-settings";
import type { StageProblem } from "@/lib/visualizer/render/types";
import type { PresetDocument, Transform } from "@/lib/visualizer/scene/types";
import { presetPath, vizApi } from "@/lib/viz-app/api";
import { setValues } from "@/lib/viz-app/editor/edit";
import { floorFacts, loadOf } from "@/lib/viz-app/editor/facts";
import { sentence } from "@/lib/viz-app/editor/fields";
import { editorHref } from "@/lib/viz-app/editor/links";
import { codeWaits, withoutCode } from "@/lib/viz-app/editor/shader";
import { layerName } from "@/lib/viz-app/editor/targets";
import { vizKeys } from "@/lib/viz-app/keys";
import { VIZ_HOME } from "@/lib/viz-app/nav";
import type { PresetRef, VizCategory, VizPresetDetail, VizSettings } from "@/lib/viz-app/types";
import { selectCurrentEntry, usePlayerStore } from "@/stores/player-store";
import { EditorContext, type EditorContextValue, type Selection } from "./context";
import { ControlsTab } from "./controls-tab";
import { DetailsTab } from "./details-tab";
import { LayersTab } from "./layers-tab";
import { NodesTab } from "./nodes-tab";
import { Preview, type Signal } from "./preview";
import { ReactTab } from "./react-tab";
import { SimpleTab } from "./simple-tab";
import { useEditorState, type EditorStart } from "./use-editor";
import { usePreviewMedia, usePreviewPalette } from "./use-media";
import { useSavePreset } from "./use-save";
import { LiveFeed, SampleClock, usePreviewStage, useShown } from "./use-stage";

type Tab = "simple" | "layers" | "react" | "nodes" | "controls" | "details";
const TABS: { id: Tab; label: string }[] = [
  { id: "simple", label: "Simple" },
  { id: "layers", label: "Layers" },
  { id: "react", label: "React to music" },
  { id: "nodes", label: "Nodes" },
  { id: "controls", label: "Controls" },
  { id: "details", label: "Details" },
];

export interface EditorProps {
  start: EditorStart;
  user: string;
  /** Where it is saved; null while it's new. */
  presetRef: PresetRef | null;
  /** What the server has now (follows other devices); null for a new one. */
  detail: VizPresetDetail | null;
  /** The preset it was opened from (the original of a copy, or of a new one), for "Run". */
  origin: Pick<VizPresetDetail, "origin" | "source_format" | "mine"> | null;
  settings: VizSettings | null;
  categories: readonly VizCategory[] | undefined;
  /** A draft this browser kept: brought back (made from what is saved now), or offered (made from an older version). */
  draft: DraftFound | null;
}

export interface DraftFound {
  doc: PresetDocument;
  /** What the editor has without it. */
  instead: PresetDocument;
  at: number;
  older: boolean;
}

/** The editor's width from which the preview and the parts stand side by side. */
const TWO_COLUMNS_PX = 896;

const timeOf = (at: number) =>
  new Date(at).toLocaleString(undefined, {
    dateStyle: "medium",
    timeStyle: "short",
  });

function previewSafety(settings: VizSettings | null, reduced: boolean): SafetySettings {
  const s = settings?.safety;
  // The editor never switches the flash limiter off; intensity and speed stay as the preset is meant.
  return {
    flashing: s?.flashing === "reduced" ? "reduced" : "standard",
    motion: reduced || s?.motion === "reduced" ? "reduced" : "standard",
    brightness: s?.brightness ?? 1,
    contrast: s?.contrast ?? 1,
    intensity: 1,
    speed: 1,
  };
}

export function Editor({ start, user, presetRef, detail, origin, settings, categories, draft }: EditorProps) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const { features } = useAuth();
  const state = useEditorState(start, user);
  const { doc, change, replace } = state;
  const wide = useMediaQuery("(min-width: 768px)");
  // Two columns when the editor itself is wide enough (the library beside it takes room); a guess until it's measured.
  const [root, setRoot] = useState<HTMLDivElement | null>(null);
  const roomy = useMediaQuery("(min-width: 1280px)");
  const [width, setWidth] = useState<number | null>(null);
  useEffect(() => {
    if (!root) return;
    const observer = new ResizeObserver(([entry]) => setWidth(Math.round(entry.contentRect.width)));
    observer.observe(root);
    return () => observer.disconnect();
  }, [root]);
  const twoColumns = width === null ? roomy : width >= TWO_COLUMNS_PX;
  const systemReduced = useReducedMotion();
  const reduced = systemReduced || settings?.safety.motion === "reduced";
  const mine = presetRef === null || Boolean(detail?.mine);
  const builtin = presetRef?.startsWith("builtin:") ?? false;

  const [tab, setTab] = useState<Tab>("simple");
  const [selected, select] = useState<Selection>(() => doc.scene.layers.at(-1)?.id ?? "scene");
  const [reacting, react] = useState<string | null>(null);
  const [problems, setProblems] = useState<readonly StageProblem[]>([]);
  const [showError, setShowError] = useState<string | null>(null);
  const [ran, setRan] = useState(false);
  // The song when one plays; otherwise the sample signal, so the picture moves from the start.
  const [signal, setSignal] = useState<Signal>(() => {
    const player = usePlayerStore.getState();
    return player.isPlaying && selectCurrentEntry(player) ? "song" : "sample";
  });
  const [container, setContainer] = useState<HTMLDivElement | null>(null);
  const sample = useMemo(() => new SampleClock(), []);
  const feed = useMemo(() => new LiveFeed(), []);
  useEffect(() => () => feed.dispose(), [feed]);

  const safety = useMemo(() => previewSafety(settings, reduced), [settings, reduced]);
  const media = usePreviewMedia(signal, doc.assets ?? []);
  const preview = usePreviewStage(container, {
    signal,
    sample,
    safety,
    feed,
    media,
  });
  usePreviewPalette(preview.stage, media);

  const waits =
    !ran &&
    codeWaits(doc, {
      origin: origin?.origin ?? detail?.origin,
      source_format: origin?.source_format ?? detail?.source_format,
      mine: origin ? origin.mine : mine,
      builtin,
    });
  const shown = useMemo(() => (waits ? withoutCode(doc) : doc), [waits, doc]);
  useShown(preview.stage, shown, presetRef, (found, error) => {
    setProblems(found);
    setShowError(error);
  });
  const facts = useMemo(() => floorFacts(doc), [doc]);
  const load = useMemo(() => loadOf(doc.scene), [doc.scene]);

  const save = useSavePreset({
    ref: presetRef,
    mine,
    user,
    state,
    original: detail,
    stage: preview.stage,
    moved: (next) => router.replace(editorHref(next)),
  });
  const refused = save.problem?.kind === "refused" ? save.problem.placed : null;

  // A refusal opens the tab (and the layer) of its first field, and brings that field into view once it's drawn.
  const first = refused?.[0];
  useEffect(() => {
    if (!first) return;
    queueMicrotask(() => {
      setTab(first.tab);
      if (first.layer) select(first.layer);
    });
    const later = window.setTimeout(() => root?.querySelector<HTMLElement>('[role="tabpanel"] [aria-invalid="true"]')?.scrollIntoView({ block: "center" }), 200);
    return () => window.clearTimeout(later);
  }, [first, root]);

  // Another device saved it: taken over while nothing here is unsaved, otherwise asked.
  const [theirs, setTheirs] = useState<VizPresetDetail | null>(null);
  const [kept, setKept] = useState<DraftFound | null>(draft);
  const { dirty, version, takeTheirs } = state;
  useEffect(() => {
    if (!detail || detail.version <= version) return;
    queueMicrotask(() => {
      if (!dirty) takeTheirs(detail.document, detail.version);
      else setTheirs(detail);
    });
  }, [detail, version, dirty, takeTheirs]);

  // Unsaved changes: warned before closing the tab and before following a link inside the app.
  const unsaved = dirty && !save.busy;
  useEffect(() => {
    if (!unsaved) return;
    const onBeforeUnload = (e: BeforeUnloadEvent) => {
      e.preventDefault();
      e.returnValue = "";
    };
    const onClick = (e: MouseEvent) => {
      const a = (e.target as HTMLElement | null)?.closest?.("a[href]") as HTMLAnchorElement | null;
      if (!a || a.target === "_blank" || a.hasAttribute("download") || e.defaultPrevented || e.metaKey || e.ctrlKey || e.shiftKey) return;
      if (new URL(a.href, window.location.href).origin !== window.location.origin) return;
      if (!window.confirm("Your changes to this preset aren’t saved. They stay in this browser as a draft. Leave anyway?")) {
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

  // Ctrl+S saves; Ctrl+Z and Ctrl+Shift+Z (or Ctrl+Y) undo and redo, except in a text field, which has its own.
  const keys = useRef({
    save: save.save,
    undo: state.undo,
    redo: state.redo,
    busy: save.busy,
  });
  useEffect(() => {
    keys.current = {
      save: save.save,
      undo: state.undo,
      redo: state.redo,
      busy: save.busy,
    };
  });
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (!(e.ctrlKey || e.metaKey) || e.altKey) return;
      const key = e.key.toLowerCase();
      if (key === "s") {
        e.preventDefault();
        if (!keys.current.busy) void keys.current.save();
        return;
      }
      const typing = (e.target as HTMLElement | null)?.closest?.("input, textarea, [contenteditable=true]");
      if (typing) return;
      if (key === "z" && !e.shiftKey) {
        e.preventDefault();
        keys.current.undo();
      } else if ((key === "z" && e.shiftKey) || key === "y") {
        e.preventDefault();
        keys.current.redo();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  const current = selected && selected !== "scene" ? doc.scene.layers.find((l) => l.id === selected) : undefined;
  const handles =
    tab === "layers" && current
      ? {
          name: layerName(current),
          transform: current.transform,
          onChange: (next: Partial<Transform>) =>
            change(
              (d) =>
                setValues(
                  d,
                  Object.entries(next).map(([k, v]) => ({
                    path: `layers.${current.id}.transform.${k}`,
                    value: v as number,
                  })),
                ),
              `handles:${current.id}`,
            ),
        }
      : null;

  const uploads = !demoRestriction(features, "uploads");
  const webgl = preview.status?.backend === "webgl2" || preview.status === null;
  // While imported code waits for "Run", the preview leaves its layers out: nothing is judged by that picture.
  const drawnControls = !waits && preview.stage && preview.status?.state === "running" && !preview.status.lite ? preview.stage.controls : null;
  const context: EditorContextValue = {
    doc,
    change,
    replace,
    refused,
    problems,
    feed,
    selected,
    select,
    reacting,
    react,
    uploads,
    codeWaits: waits,
    runCode: () => setRan(true),
    wide,
    drawnControls,
  };

  const status = save.busy ? "Saving…" : !presetRef ? "Not saved yet" : dirty ? (state.draftKept ? "Changes not saved, kept in this browser" : "Changes not saved") : mine ? "Saved" : "No changes yet";
  const saveLabel = !presetRef ? "Save" : mine ? "Save" : "Save as my copy";
  const takeSaved = async () => {
    if (!presetRef) return;
    const fresh = await queryClient.fetchQuery({
      queryKey: vizKeys.preset(presetRef),
      queryFn: () => vizApi.preset(presetRef),
      staleTime: 0,
    });
    state.takeTheirs(fresh.document, fresh.version);
    setTheirs(null);
    save.clearProblem();
  };

  const toolbar = (
    <div className="flex flex-wrap items-center gap-2 border-b border-border pb-3">
      <Button asChild variant="ghost" size="sm" className="-ml-2">
        <Link href={VIZ_HOME}>
          <ArrowLeft className="size-4" aria-hidden />
          Presets
        </Link>
      </Button>
      <div className="min-w-[12rem] flex-1">
        <h1 className="truncate text-lg font-semibold" data-testid="viz-edit-name">
          {doc.meta.name || "New preset"}
        </h1>
        <p className="text-xs text-muted-foreground" aria-live="polite" data-testid="viz-edit-status">
          {status}
          {!mine && presetRef && (presetRef.startsWith("builtin:") ? " · Comes with Sonara: saving makes it your own copy" : " · Not yours: saving makes it your own copy")}
        </p>
      </div>
      {/* The actions wrap as one group, so on a phone they sit together on a line of their own. */}
      <div className="ml-auto flex items-center gap-1">
        <Button type="button" variant="ghost" size="icon" aria-label="Undo" title="Undo (Ctrl+Z)" disabled={!state.canUndo} onClick={state.undo}>
          <Undo2 className="size-4" aria-hidden />
        </Button>
        <Button type="button" variant="ghost" size="icon" aria-label="Redo" title="Redo (Ctrl+Shift+Z)" disabled={!state.canRedo} onClick={state.redo}>
          <Redo2 className="size-4" aria-hidden />
        </Button>
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <Button type="button" variant="ghost" size="icon" aria-label="More">
              <MoreHorizontal className="size-4" aria-hidden />
            </Button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end">
            <DropdownMenuItem disabled={!state.saved || !dirty} onSelect={state.reset}>
              Back to what is saved
            </DropdownMenuItem>
            {presetRef && (
              <DropdownMenuItem disabled={save.busy} onSelect={() => void save.saveCopy()}>
                Save as a copy
              </DropdownMenuItem>
            )}
            {presetRef && (
              <>
                <DropdownMenuSeparator />
                <DropdownMenuItem asChild>
                  <a href={`${API_BASE}${presetPath(presetRef)}/export`} download>
                    <Download className="size-4" aria-hidden />
                    Download the saved file
                  </a>
                </DropdownMenuItem>
              </>
            )}
          </DropdownMenuContent>
        </DropdownMenu>
        <Button type="button" onClick={() => void save.save()} disabled={save.busy || (presetRef !== null && mine && !dirty)} data-testid="viz-edit-save">
          {save.busy ? "Saving…" : saveLabel}
        </Button>
      </div>
    </div>
  );

  const banners = (
    <div className="grid gap-2 empty:hidden" aria-live="polite">
      {kept && !kept.older && (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-border bg-muted/50 px-3 py-2 text-sm" role="status" data-testid="viz-edit-draft">
          <span>Your changes from {timeOf(kept.at)} that weren&apos;t saved are back.</span>
          <Button
            type="button"
            size="sm"
            variant="ghost"
            onClick={() => {
              change(() => kept.instead);
              state.dropLocal();
              setKept(null);
            }}
          >
            Discard them
          </Button>
        </div>
      )}
      {kept?.older && (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-border bg-muted/50 px-3 py-2 text-sm" role="status" data-testid="viz-edit-draft">
          <span>There are changes from {timeOf(kept.at)} that weren&apos;t saved, made to an older version of this preset.</span>
          <span className="flex gap-2">
            <Button
              type="button"
              size="sm"
              variant="outline"
              onClick={() => {
                change(() => kept.doc);
                setKept(null);
              }}
            >
              Bring them back
            </Button>
            <Button
              type="button"
              size="sm"
              variant="ghost"
              onClick={() => {
                state.dropLocal();
                setKept(null);
              }}
            >
              Discard them
            </Button>
          </span>
        </div>
      )}
      {theirs && (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-border bg-muted/50 px-3 py-2 text-sm" role="status">
          <span>This preset was saved somewhere else in the meantime.</span>
          <span className="flex gap-2">
            <Button type="button" size="sm" variant="outline" onClick={() => void takeSaved()}>
              Take the saved one
            </Button>
            <Button type="button" size="sm" variant="ghost" onClick={() => setTheirs(null)}>
              Keep editing mine
            </Button>
          </span>
        </div>
      )}
      {save.problem && save.problem.kind !== "conflict" && (
        <p className="rounded-md border border-destructive/40 bg-destructive/10 px-3 py-2 text-sm text-destructive" role="alert" data-testid="viz-edit-problem">
          {save.problem.message}
          {save.problem.kind === "refused" && save.problem.placed.some((p) => p.at === "document") && ` ${sentence(save.problem.placed.find((p) => p.at === "document")!.messages)}`}
        </p>
      )}
      {save.notes.length > 0 && (
        <div className="flex items-start justify-between gap-2 rounded-md border border-border px-3 py-2 text-sm" role="status">
          <div>
            <p className="font-medium">Saved, with changes:</p>
            <ul className="list-disc pl-5 text-muted-foreground">
              {save.notes.map((n, i) => (
                <li key={`${n.path}-${i}`}>{sentence([n.message])}</li>
              ))}
            </ul>
          </div>
          <Button type="button" size="sm" variant="ghost" onClick={save.clearNotes}>
            OK
          </Button>
        </div>
      )}
      {save.still === "failed" && <p className="text-xs text-muted-foreground">Saved. The still picture for its card couldn&apos;t be made this time.</p>}
      {showError && <p className="text-sm text-destructive">{showError}</p>}
    </div>
  );

  const tabs = (
    <Tabs value={tab} onValueChange={(v) => setTab(v as Tab)} className="min-w-0 gap-4">
      <TabsList className="h-auto w-full flex-wrap justify-start group-data-horizontal/tabs:h-auto" aria-label="Parts of the editor">
        {TABS.map((t) => (
          <TabsTrigger key={t.id} value={t.id} className="flex-none" data-testid={`viz-tab-${t.id}`}>
            {t.label}
            {refused?.some((p) => p.tab === t.id) && <span className="size-1.5 rounded-full bg-destructive" aria-label="has problems" role="img" />}
          </TabsTrigger>
        ))}
      </TabsList>
      <TabsContent value="simple">
        <SimpleTab onControls={wide ? () => setTab("controls") : undefined} />
      </TabsContent>
      <TabsContent value="layers">
        <LayersTab webgl={webgl} />
      </TabsContent>
      <TabsContent value="react">
        <ReactTab />
      </TabsContent>
      <TabsContent value="nodes">{tab === "nodes" && <NodesTab />}</TabsContent>
      <TabsContent value="controls">
        <ControlsTab />
      </TabsContent>
      <TabsContent value="details">
        <DetailsTab facts={facts} categories={categories} />
      </TabsContent>
    </Tabs>
  );

  const previewPart = (
    <Preview
      name={doc.meta.name}
      stageRef={setContainer}
      signal={signal}
      onSignal={setSignal}
      sample={sample}
      status={preview.status}
      hubStatus={preview.hubStatus}
      stats={preview.stats}
      failed={preview.failed}
      facts={facts}
      load={load}
      waiting={waits}
      onRun={() => setRan(true)}
      handles={handles}
      reduced={reduced}
      compact={!wide}
      sticky={!twoColumns}
      after={twoColumns ? null : tabs}
    />
  );

  return (
    <EditorContext.Provider value={context}>
      <div ref={setRoot} className="grid min-w-0 gap-4" data-testid="viz-editor">
        {toolbar}
        {banners}
        {/* The preview keeps its place in the tree in both layouts, so its stage isn't made again. */}
        <div className={cn("grid min-w-0 gap-6", twoColumns && "grid-cols-[minmax(0,5fr)_minmax(0,6fr)] items-start")}>
          <div className={cn("min-w-0", twoColumns && "sticky top-2")}>{previewPart}</div>
          {twoColumns && <div className="min-w-0">{tabs}</div>}
        </div>
      </div>
      <AlertDialog open={save.problem?.kind === "conflict"} onOpenChange={(open) => !open && save.clearProblem()}>
        <AlertDialogContent className="data-[size=default]:max-w-[calc(100vw-1.5rem)] data-[size=default]:sm:max-w-lg" data-testid="viz-edit-conflict">
          <AlertDialogHeader>
            <AlertDialogTitle>Saved somewhere else in the meantime</AlertDialogTitle>
            <AlertDialogDescription>
              Somebody, or you on another device, saved this preset after you opened it. Keep your changes as a copy of your own, or take the saved one instead of your changes.
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>Cancel</AlertDialogCancel>
            <Button type="button" variant="outline" onClick={() => void takeSaved()}>
              Take the saved one
            </Button>
            <Button type="button" onClick={() => void save.saveCopy()}>
              Keep mine as a copy
            </Button>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </EditorContext.Provider>
  );
}
