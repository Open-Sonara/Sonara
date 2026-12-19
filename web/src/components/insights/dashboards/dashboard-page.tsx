"use client";

/**
 * Sonara Insights (Phase 43, 58.35): one dashboard (`/insights/dashboards/<id>`): its widgets with one period, comparison and
 * filter for all of them, and changing it. Changes are kept in a draft until they're saved (`lib/insights/w4/drafts.ts`).
 */
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { ChevronDown, EllipsisVertical, LayoutDashboard, Maximize2, Minimize2, Pencil, Plus, Printer, RefreshCw } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { toast } from "sonner";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { EmptyState, ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { nodeText } from "@/lib/insights/filters";
import { insightsKeys } from "@/lib/insights/keys";
import { insightsPageBuilt } from "@/lib/insights/nav";
import { COMPARE_LABELS, periodText } from "@/lib/insights/period";
import { useInsightsStatus, useInsightsVocabulary } from "@/lib/insights/use-insights";
import { dashboardsApi, reportsApi } from "@/lib/insights/w4/api";
import { addSection, addWidget, freshId, MAX_WIDGETS, updateWidget, widgetsOf, widgetTitle } from "@/lib/insights/w4/dashboard";
import { type Draft, draftChanged, useDrafts } from "@/lib/insights/w4/drafts";
import { isGone, widgetProblems } from "@/lib/insights/w4/problems";
import { reportOf } from "@/lib/insights/w4/report";
import type { Dashboard, DashboardConfig, Widget } from "@/lib/insights/w4/types";
import { useDashboardView } from "@/lib/insights/w4/use-dashboard-view";
import { keepDashboard, refreshWidgets, useDashboard, useDashboards, usePresets } from "@/lib/insights/w4/use-dashboards";
import { useFullscreen } from "@/lib/insights/w4/use-fullscreen";
import { useFilterNames } from "@/lib/insights/w4/use-values";
import { cn } from "@/lib/utils";
import { type Behind, BehindSheet } from "../behind/behind-sheet";
import { ExportDialog } from "../export-dialog";
import { Note } from "../parts";
import "../print.css";
import { ShareSlot } from "../share-slot";
import { InsightsToolbar } from "../toolbar";
import { WidgetBuilder } from "../widgets/widget-builder";
import { DashboardDialogs, type DashboardDoing, DashboardMenuItems } from "./dashboard-actions";
import { ConflictDialog, EditBar } from "./edit-bar";
import { DashboardGrid } from "./grid";

const LINK = "rounded-sm font-medium text-foreground underline underline-offset-4 outline-none focus-visible:ring-2 focus-visible:ring-ring";
const NO_PROBLEMS: { at: ReadonlyMap<string, string>; rest: string[] } = { at: new Map(), rest: [] };

export function DashboardPage({ id }: { id: string }) {
  const found = useDashboard(id);
  // Changes that aren't saved stay on the page, also when somebody deleted it meanwhile
  const changing = useDrafts((s) => id in s.drafts);
  if (found.isPending)
    return (
      <LoadingRegion label="Loading the dashboard">
        <ListSkeleton rows={4} />
      </LoadingRegion>
    );
  const gone = isGone(found.error);
  if (found.data && (!gone || changing)) return <Shown key={found.data.id} dashboard={found.data} stale={found.isError} />;
  if (gone)
    return (
      <EmptyState
        icon={LayoutDashboard}
        title="This dashboard isn’t there"
        description="It was deleted, or it belongs to somebody else."
        action={
          <Button asChild variant="outline">
            <Link href="/insights/dashboards?all=1">All dashboards</Link>
          </Button>
        }
      />
    );
  return <ErrorState error={found.error} title="Couldn’t load the dashboard" onRetry={() => void found.refetch()} />;
}

function Shown({ dashboard, stale }: { dashboard: Dashboard; stale: boolean }) {
  const { id } = dashboard;
  const client = useQueryClient();
  const router = useRouter();
  const canCreate = useInsightsStatus().data?.can_create ?? false;
  const datasets = useInsightsVocabulary().data?.datasets;
  const presets = usePresets().data;
  const draft = useDrafts((s) => s.drafts[id]);
  const { begin, change, undo, drop, rebase } = useDrafts.getState();
  const config = draft?.config ?? dashboard.config;
  const edit = useCallback((how: (config: DashboardConfig) => DashboardConfig) => change(id, how), [change, id]);
  const view = useDashboardView(config, draft ? edit : null);
  const [behind, setBehind] = useState<Behind | null>(null);
  const [building, setBuilding] = useState<{ widget?: Widget; section: number } | null>(null);
  const [doing, setDoing] = useState<DashboardDoing | null>(null);
  const [exporting, setExporting] = useState(false);
  const [discarding, setDiscarding] = useState(false);
  const [problems, setProblems] = useState(NO_PROBLEMS);
  const [conflict, setConflict] = useState(false);
  const root = useRef<HTMLDivElement>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const full = useFullscreen();
  const widgets = widgetsOf(config);
  const changed = draftChanged(draft);
  const titleOf = (w: Widget) => widgetTitle(w, { presets, datasets, titles: dashboard.titles });

  useEffect(() => {
    if (!changed) return;
    const ask = (e: BeforeUnloadEvent) => {
      e.preventDefault();
      e.returnValue = "";
    };
    window.addEventListener("beforeunload", ask);
    return () => window.removeEventListener("beforeunload", ask);
  }, [changed]);

  const toHeading = () => requestAnimationFrame(() => heading.current?.focus());
  const saved = (next: Dashboard) => {
    keepDashboard(client, next);
    drop(next.id);
    setConflict(false);
    setProblems(NO_PROBLEMS);
    toast.success("Saved");
    toHeading();
  };
  const save = useMutation({
    mutationFn: ({ version, config: mine }: Pick<Draft, "version" | "config">) => dashboardsApi.update(id, { version, config: mine }),
    onSuccess: saved,
    onError: (error) => {
      if (isApiError(error) && error.status === 409) return setConflict(true);
      const found = widgetProblems(error, config);
      setProblems(found.at.size || found.rest.length ? found : { at: new Map(), rest: [errorMessage(error, "Couldn’t save the dashboard.")] });
      requestAnimationFrame(() => root.current?.querySelector<HTMLElement>("[role=alert]")?.scrollIntoView?.({ block: "center" }));
    },
  });
  const copy = useMutation({
    mutationFn: () => dashboardsApi.create({ name: `${dashboard.name.slice(0, 110)} (mine)`, description: dashboard.description, icon: dashboard.icon, config }),
    onSuccess: (next) => {
      keepDashboard(client, next);
      drop(id);
      setConflict(false);
      toast.success(`Saved as “${next.name}”`);
      router.push(`/insights/dashboards/${next.id}`);
    },
  });
  const saveOver = useMutation({
    mutationFn: async () => {
      const latest = await dashboardsApi.get(id);
      rebase(latest);
      return dashboardsApi.update(id, { version: latest.version, config });
    },
    onSuccess: saved,
  });
  const takeTheirs = () => {
    drop(id);
    setConflict(false);
    void client.invalidateQueries({ queryKey: insightsKeys.dashboard(id) });
    toHeading();
  };

  const snapshot = useMutation({
    mutationFn: () => dashboardsApi.snapshot(id),
    onSuccess: ({ run }) =>
      toast.success("Keeping what the dashboard shows now", insightsPageBuilt("reports") ? { action: { label: "Open", onClick: () => router.push(`/insights/reports?run=${run.id}`) } } : undefined),
    onError: (error) => toast.error(errorMessage(error, "Couldn’t keep it.")),
  });
  const toReport = useMutation({
    mutationFn: () => reportsApi.create({ name: dashboard.name, description: dashboard.description, config: reportOf(config) }),
    onSuccess: (report) => {
      toast.success("Made a report of it");
      router.push(`/insights/reports/${report.id}`);
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t make a report of it.")),
  });

  const add = (section: number) => {
    if (widgets.length >= MAX_WIDGETS) toast.error(`A dashboard holds ${MAX_WIDGETS} widgets. Remove one first.`);
    else setBuilding({ section });
  };
  const empty = widgets.length === 0;

  return (
    <div
      ref={root}
      data-print-root
      className={cn("grid min-w-0 content-start gap-5", full.on && "scrollbar-thin fixed inset-0 z-40 overflow-y-auto bg-background p-4 md:p-8")}
      data-testid="dashboard-page"
      data-editing={draft ? "" : undefined}
    >
      <header className="grid min-w-0 gap-3">
        <div className="flex min-w-0 flex-wrap items-start justify-between gap-x-4 gap-y-3">
          <div className="grid min-w-0 gap-1">
            <div className="flex min-w-0 flex-wrap items-center gap-2">
              <h2 ref={heading} tabIndex={-1} className="min-w-0 text-xl font-semibold tracking-tight break-words outline-none" dir="auto">
                {dashboard.name}
              </h2>
              {!full.on && <Switcher id={id} />}
              {dashboard.administrative && <Badge variant="outline">Administrative</Badge>}
            </div>
            {dashboard.description && (
              <p className="max-w-prose text-sm text-pretty text-muted-foreground" dir="auto">
                {dashboard.description}
              </p>
            )}
          </div>
          {!draft && (
            <div className="flex flex-wrap items-center gap-2 print:hidden">
              {canCreate && (
                <Button variant="outline" onClick={() => begin(dashboard)} data-testid="dashboard-edit">
                  <Pencil aria-hidden /> Edit
                </Button>
              )}
              {!empty && !full.on && <ShareSlot target={{ kind: "dashboard", name: dashboard.name, dashboardId: id }} />}
              <Button variant="outline" size="icon" onClick={full.toggle} aria-label={full.on ? "Leave full screen" : "Full screen"} data-testid="dashboard-fullscreen">
                {full.on ? <Minimize2 aria-hidden /> : <Maximize2 aria-hidden />}
              </Button>
              <DropdownMenu>
                <DropdownMenuTrigger asChild>
                  <Button variant="outline" size="icon" aria-label="More about this dashboard" data-testid="dashboard-menu">
                    <EllipsisVertical aria-hidden />
                  </Button>
                </DropdownMenuTrigger>
                <DropdownMenuContent align="end" className="w-60">
                  <DropdownMenuItem onSelect={() => void refreshWidgets(client, widgets, view.frame)}>
                    <RefreshCw aria-hidden /> Count everything again
                  </DropdownMenuItem>
                  <DropdownMenuItem onSelect={() => setTimeout(() => window.print(), 150)}>
                    <Printer aria-hidden /> Print
                  </DropdownMenuItem>
                  {canCreate && (
                    <>
                      <DropdownMenuSeparator />
                      <DropdownMenuItem onSelect={() => snapshot.mutate()} disabled={empty}>
                        Keep what it shows now
                      </DropdownMenuItem>
                      <DropdownMenuItem onSelect={() => toReport.mutate()} disabled={empty}>
                        Make a report of it
                      </DropdownMenuItem>
                      <DropdownMenuItem onSelect={() => setExporting(true)} disabled={empty}>
                        Save the numbers as a file
                      </DropdownMenuItem>
                    </>
                  )}
                  <DashboardMenuItems dashboard={dashboard} canCreate={canCreate} start={setDoing} onCopied={(next) => router.push(`/insights/dashboards/${next.id}`)} />
                </DropdownMenuContent>
              </DropdownMenu>
            </div>
          )}
        </div>
        <PrintedFrame view={view} config={config} />
        <div className="print:hidden">
          {draft && <p className="mb-2 text-sm text-muted-foreground">For every widget that doesn’t say otherwise:</p>}
          <InsightsToolbar view={view.toolbar} />
          {draft && config.period && (
            <Button variant="link" size="sm" className="mt-1 px-0" onClick={() => edit((c) => ({ ...c, period: null }))}>
              Use my usual period
            </Button>
          )}
          {!draft && view.changed && (
            <p className="mt-2 text-sm text-muted-foreground" data-testid="dashboard-overridden">
              Only for now.{" "}
              <button type="button" className={LINK} onClick={view.reset}>
                Back to how it’s saved
              </button>
            </p>
          )}
          {!draft && config.filters && <OwnFilter view={view} config={config} />}
        </div>
      </header>

      {stale && <Note>Couldn’t check whether this dashboard changed. It’s shown as it was last loaded.</Note>}
      {!draft && dashboard.missing.some((m) => m.widget === null) && (
        <Note testId="dashboard-missing">Something the dashboard’s filter names is no longer in your library. Edit the dashboard to choose again.</Note>
      )}

      {draft && (
        <EditBar
          changed={changed}
          outdated={draft.version < dashboard.version}
          saving={save.isPending}
          canUndo={draft.past.length > 0}
          sections={config.sections.length}
          onConflict={() => setConflict(true)}
          onAdd={() => add(Math.max(0, config.sections.length - 1))}
          onSection={() => edit((c) => addSection(c, ""))}
          onUndo={() => undo(id)}
          onDiscard={() => {
            if (changed) setDiscarding(true);
            else {
              drop(id);
              toHeading();
            }
          }}
          onSave={() => save.mutate(draft)}
        />
      )}
      {draft && problems.rest.length > 0 && (
        <div role="alert" className="grid gap-1 rounded-lg border border-destructive/30 bg-destructive/5 p-3 text-sm">
          {problems.rest.map((p) => (
            <p key={p}>{p}</p>
          ))}
        </div>
      )}

      {!view.ready ? (
        <LoadingRegion label="Loading the widgets">
          <ListSkeleton rows={4} />
        </LoadingRegion>
      ) : empty && !draft ? (
        <EmptyState
          icon={LayoutDashboard}
          title="No widgets yet"
          description={canCreate ? "Add the numbers and charts you want to see together." : "There is nothing on this dashboard."}
          action={
            canCreate ? (
              <Button
                onClick={() => {
                  begin(dashboard);
                  setBuilding({ section: 0 });
                }}
              >
                <Plus aria-hidden /> Add a widget
              </Button>
            ) : undefined
          }
        />
      ) : (
        <DashboardGrid
          config={config.sections.length ? config : { ...config, sections: [{ title: "", widgets: [] }] }}
          dashboardId={id}
          frame={view.frame}
          now={view.now}
          savedWidgets={!draft}
          titleOf={titleOf}
          onBehind={setBehind}
          editing={
            draft && {
              change: (how) => {
                edit(how);
                if (problems !== NO_PROBLEMS) setProblems(NO_PROBLEMS);
              },
              onEdit: (widget) => setBuilding({ widget, section: 0 }),
              onAdd: add,
              onRemoved: (_, title) => toast(`Removed “${title}”`, { action: { label: "Undo", onClick: () => undo(id) } }),
              problems: problems.at,
            }
          }
        />
      )}

      {behind && <BehindSheet behind={behind} onClose={() => setBehind(null)} />}
      {building && (
        <WidgetBuilder
          widget={building.widget}
          frame={view.frame}
          onClose={() => setBuilding(null)}
          onDone={(widget) => {
            const at = building.widget?.id;
            edit((c) => (at ? updateWidget(c, at, () => ({ ...widget, id: at })) : addWidget(c, { ...widget, id: freshId(c) }, building.section)));
            setProblems(NO_PROBLEMS);
            setBuilding(null);
          }}
        />
      )}
      {exporting && <ExportDialog ask={{ kind: "report", dashboard_id: id }} name={dashboard.name} people={dashboard.administrative} onClose={() => setExporting(false)} />}
      <DashboardDialogs doing={doing} onClose={() => setDoing(null)} onDeleted={() => router.replace("/insights/dashboards?all=1")} />
      <ConfirmDialog
        open={discarding}
        onOpenChange={setDiscarding}
        title="Throw away your changes?"
        description="The dashboard goes back to how it was last saved."
        confirmLabel="Throw away"
        destructive
        onConfirm={() => {
          drop(id);
          setProblems(NO_PROBLEMS);
          toHeading();
        }}
      />
      <ConflictDialog
        open={conflict}
        busy={saveOver.isPending || copy.isPending}
        error={saveOver.error ?? copy.error}
        onClose={() => setConflict(false)}
        onOver={() => saveOver.mutate()}
        onCopy={() => copy.mutate()}
        onTheirs={takeTheirs}
      />
    </div>
  );
}

/** Goes to another dashboard, or to all of them. */
function Switcher({ id }: { id: string }) {
  const others = (useDashboards().data?.items ?? []).filter((d) => d.id !== id);
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button variant="ghost" size="icon-sm" aria-label="Open another dashboard" data-testid="dashboard-switch" className="print:hidden">
          <ChevronDown aria-hidden />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent className="w-64">
        {others.map((d) => (
          <DropdownMenuItem key={d.id} asChild>
            <Link href={`/insights/dashboards/${d.id}`}>
              <span className="truncate" dir="auto">
                {d.name}
              </span>
            </Link>
          </DropdownMenuItem>
        ))}
        {others.length > 0 && <DropdownMenuSeparator />}
        <DropdownMenuItem asChild>
          <Link href="/insights/dashboards?all=1">All dashboards</Link>
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

type View = ReturnType<typeof useDashboardView>;

function OwnFilter({ view, config }: { view: View; config: DashboardConfig }) {
  const { names, waiting } = useFilterNames(view.toolbar.dataset, config.filters ?? null);
  if (!config.filters || !view.toolbar.dataset) return null;
  return (
    <p className="mt-2 text-sm text-pretty text-muted-foreground" data-testid="dashboard-own-filter">
      This dashboard is about: <span dir="auto">{nodeText(config.filters, view.toolbar.dataset.fields, names, waiting ? "…" : undefined)}</span>.
    </p>
  );
}

/** On paper the pickers are left out, so it says what they were set to. */
function PrintedFrame({ view, config }: { view: View; config: DashboardConfig }) {
  const { period, compare, filter, dataset } = view.toolbar;
  const { names } = useFilterNames(dataset, filter);
  const about = useMemo(() => [config.filters, filter].flatMap((f) => (f && dataset ? [nodeText(f, dataset.fields, names)] : [])), [config.filters, filter, dataset, names]);
  return (
    <p className="hidden text-sm print:block">
      {[periodText(period), compare && `compared with ${COMPARE_LABELS[compare].toLocaleLowerCase()}`].filter(Boolean).join(", ")}
      {about.length > 0 && `. Only: ${[...new Set(about)].join(", ")}`}.
    </p>
  );
}
