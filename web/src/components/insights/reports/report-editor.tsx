"use client";

/**
 * Sonara Insights (Phase 43, 58.38): changing what is in a report, with the numbers of now. It works like a dashboard with one
 * section: the same grid, drafts, undo and conflicts.
 */
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { insightsKeys } from "@/lib/insights/keys";
import { useInsightsVocabulary } from "@/lib/insights/use-insights";
import { reportsApi } from "@/lib/insights/w4/api";
import { addWidget, freshId, MAX_WIDGETS, updateWidget, widgetsOf, widgetTitle } from "@/lib/insights/w4/dashboard";
import { type Draft, draftChanged, useDrafts } from "@/lib/insights/w4/drafts";
import { widgetProblems } from "@/lib/insights/w4/problems";
import { asPage, asReport, automaticText } from "@/lib/insights/w4/report";
import type { DashboardConfig, Report, Widget } from "@/lib/insights/w4/types";
import { useDashboardView } from "@/lib/insights/w4/use-dashboard-view";
import { usePresets } from "@/lib/insights/w4/use-dashboards";
import { keepReport } from "@/lib/insights/w4/use-reports";
import { ConflictDialog, EditBar } from "../dashboards/edit-bar";
import { DashboardGrid } from "../dashboards/grid";
import { InsightsToolbar } from "../toolbar";
import { WidgetBuilder } from "../widgets/widget-builder";

const NO_PROBLEMS: { at: ReadonlyMap<string, string>; rest: string[] } = { at: new Map(), rest: [] };

export function ReportEditor({ report, draft, onDone }: { report: Report; draft: Draft; onDone: () => void }) {
  const { id } = report;
  const client = useQueryClient();
  const router = useRouter();
  const datasets = useInsightsVocabulary().data?.datasets;
  const presets = usePresets().data;
  const { change, undo, drop, rebase } = useDrafts.getState();
  const { config } = draft;
  const changed = draftChanged(draft);
  const edit = useCallback((how: (config: DashboardConfig) => DashboardConfig) => change(id, how), [change, id]);
  const view = useDashboardView(config, edit);
  const period = config.period ?? report.automatic_period;
  const frame = { ...view.frame, period };
  const [building, setBuilding] = useState<{ widget?: Widget } | null>(null);
  const [discarding, setDiscarding] = useState(false);
  const [conflict, setConflict] = useState(false);
  const [problems, setProblems] = useState(NO_PROBLEMS);
  const widgets = widgetsOf(config);

  useEffect(() => {
    if (!changed) return;
    const ask = (e: BeforeUnloadEvent) => {
      e.preventDefault();
      e.returnValue = "";
    };
    window.addEventListener("beforeunload", ask);
    return () => window.removeEventListener("beforeunload", ask);
  }, [changed]);

  const finish = (next?: Report) => {
    if (next) {
      keepReport(client, next);
      toast.success("Saved");
    }
    drop(id);
    onDone();
  };
  const save = useMutation({
    mutationFn: () => reportsApi.update(id, { version: draft.version, config: asReport(config) }),
    onSuccess: finish,
    onError: (error) => {
      if (isApiError(error) && error.status === 409) return setConflict(true);
      const found = widgetProblems(error, { widgets });
      setProblems(found.at.size || found.rest.length ? found : { at: new Map(), rest: [errorMessage(error, "Couldn’t save the report.")] });
    },
  });
  const copy = useMutation({
    mutationFn: () => reportsApi.create({ name: `${report.name.slice(0, 110)} (mine)`, description: report.description, config: asReport(config) }),
    onSuccess: (next) => {
      keepReport(client, next);
      drop(id);
      toast.success(`Saved as “${next.name}”`);
      router.push(`/insights/reports/${next.id}`);
    },
  });
  const saveOver = useMutation({
    mutationFn: async () => {
      const latest = await reportsApi.get(id);
      rebase({ id, version: latest.version, config: asPage(latest.config) });
      return reportsApi.update(id, { version: latest.version, config: asReport(config) });
    },
    onSuccess: finish,
  });
  const add = () => {
    if (widgets.length >= MAX_WIDGETS) toast.error(`A report holds ${MAX_WIDGETS} widgets. Remove one first.`);
    else setBuilding({});
  };

  return (
    <section aria-label="Changing what is in the report" className="grid min-w-0 gap-5" data-testid="report-editor">
      <div className="grid gap-2">
        <p className="text-sm text-muted-foreground">For every widget that doesn’t say otherwise:</p>
        <InsightsToolbar view={{ ...view.toolbar, period }} />
        {config.period ? (
          <Button variant="link" size="sm" className="justify-self-start px-0" onClick={() => edit((c) => ({ ...c, period: null }))}>
            Let it move along with each one that’s made
          </Button>
        ) : (
          <p className="text-sm text-pretty text-muted-foreground">Each one is about {automaticText(report.automatic_period)}. Choose a period only if it should always be that one.</p>
        )}
      </div>
      <EditBar
        what="report"
        changed={changed}
        outdated={draft.version < report.version}
        saving={save.isPending}
        canUndo={draft.past.length > 0}
        sections={null}
        onConflict={() => setConflict(true)}
        onAdd={add}
        onUndo={() => undo(id)}
        onDiscard={() => (changed ? setDiscarding(true) : finish())}
        onSave={() => (widgets.length ? save.mutate() : setProblems({ at: new Map(), rest: ["A report needs at least one widget."] }))}
      />
      {problems.rest.length > 0 && (
        <div role="alert" className="grid gap-1 rounded-lg border border-destructive/30 bg-destructive/5 p-3 text-sm">
          {problems.rest.map((p) => (
            <p key={p}>{p}</p>
          ))}
        </div>
      )}
      <DashboardGrid
        config={config}
        dashboardId={null}
        frame={frame}
        now={{}}
        savedWidgets={false}
        titleOf={(w) => widgetTitle(w, { presets, datasets, titles: report.titles })}
        onBehind={() => undefined}
        editing={{
          change: (how) => {
            edit(how);
            if (problems !== NO_PROBLEMS) setProblems(NO_PROBLEMS);
          },
          onEdit: (widget) => setBuilding({ widget }),
          onAdd: add,
          onRemoved: (_, title) => toast(`Removed “${title}”`, { action: { label: "Undo", onClick: () => undo(id) } }),
          problems: problems.at,
        }}
      />
      {building && (
        <WidgetBuilder
          widget={building.widget}
          frame={frame}
          what="report"
          onClose={() => setBuilding(null)}
          onDone={(widget) => {
            const at = building.widget?.id;
            edit((c) => (at ? updateWidget(c, at, () => ({ ...widget, id: at })) : addWidget(c, { ...widget, id: freshId(c) })));
            setProblems(NO_PROBLEMS);
            setBuilding(null);
          }}
        />
      )}
      <ConfirmDialog open={discarding} onOpenChange={setDiscarding} title="Throw away your changes?" description="The report goes back to how it was last saved." confirmLabel="Throw away" destructive onConfirm={() => finish()} />
      <ConflictDialog
        what="report"
        open={conflict}
        busy={saveOver.isPending || copy.isPending}
        error={saveOver.error ?? copy.error}
        onClose={() => setConflict(false)}
        onOver={() => saveOver.mutate()}
        onCopy={() => copy.mutate()}
        onTheirs={() => {
          void client.invalidateQueries({ queryKey: insightsKeys.report(id) });
          finish();
        }}
      />
    </section>
  );
}
