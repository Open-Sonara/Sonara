"use client";

/** Sonara Insights (Phase 43, 58.38, 58.46): what a new report starts from: a template, a dashboard, or widgets one chooses. */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { FileText } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectGroup, SelectItem, SelectLabel, SelectTrigger, SelectValue } from "@/components/ui/select";
import { ErrorState, ListSkeleton } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { flowApi, flowKeys } from "@/lib/flow/api";
import { canUseFlow } from "@/lib/flow/flow-access";
import { dashboardsApi, reportsApi } from "@/lib/insights/w4/api";
import { freshId, NAME_MAX } from "@/lib/insights/w4/dashboard";
import { useDrafts } from "@/lib/insights/w4/drafts";
import { asPage, reportOf } from "@/lib/insights/w4/report";
import { scheduleText } from "@/lib/insights/w4/schedule";
import type { Report, ReportTemplate, Widget } from "@/lib/insights/w4/types";
import { useDashboards } from "@/lib/insights/w4/use-dashboards";
import { useOpener } from "@/components/ui/use-focus-return";
import { keepReport, useReportTemplates } from "@/lib/insights/w4/use-reports";
import { LeftOutList, someOf } from "../dashboards/dashboards-page";
import { WidgetBuilder } from "../widgets/widget-builder";

export const reportHref = (id: string) => `/insights/reports/${id}`;

function useMade() {
  const client = useQueryClient();
  const router = useRouter();
  return (report: Report) => {
    keepReport(client, report);
    router.push(reportHref(report.id));
  };
}

// --- templates ------------------------------------------------------------------------------------------------------------

export function ReportTemplates({ full }: { full: boolean }) {
  const templates = useReportTemplates();
  const [chosen, setChosen] = useState<ReportTemplate | null>(null);
  const usable = templates.data?.filter((t) => t.available) ?? [];
  const later = templates.data?.filter((t) => !t.available) ?? [];
  return (
    <section aria-labelledby="report-templates" className="grid min-w-0 gap-3">
      <div className="grid gap-0.5">
        <h3 id="report-templates" className="text-base font-semibold tracking-tight">
          Start from a template
        </h3>
        <p className="text-sm text-muted-foreground">You can change everything afterwards.</p>
      </div>
      {templates.isPending ? (
        <ListSkeleton rows={3} />
      ) : templates.isError ? (
        <ErrorState error={templates.error} title="Couldn’t load the templates" onRetry={() => void templates.refetch()} />
      ) : (
        <>
          {usable.length > 0 && (
            <ul className="grid gap-2" data-testid="report-templates">
              {usable.map((t) => (
                <li key={t.key} className="flex min-w-0 flex-wrap items-start gap-3 rounded-xl border p-3 sm:flex-nowrap">
                  <FileText className="mt-0.5 size-4.5 shrink-0 text-muted-foreground" aria-hidden />
                  <div className="grid min-w-0 flex-1 gap-1">
                    <p className="text-sm font-medium">{t.name}</p>
                    <p className="text-sm text-pretty text-muted-foreground">{t.description}</p>
                    <p className="text-xs text-pretty text-muted-foreground">
                      {someOf(t.widgets)}. {scheduleText(t.schedule)}, if you turn that on.
                    </p>
                    {t.left_out.length > 0 && <LeftOutList items={t.left_out} />}
                  </div>
                  <Button variant="outline" size="sm" className="shrink-0" disabled={full} onClick={() => setChosen(t)} aria-label={`Use “${t.name}”`} data-testid={`template-${t.key}`}>
                    Use
                  </Button>
                </li>
              ))}
            </ul>
          )}
          {later.length > 0 && (
            <p className="text-sm text-pretty text-muted-foreground">Not possible here yet, because this server or your account has none of the data they show: {later.map((t) => t.name).join(", ")}.</p>
          )}
        </>
      )}
      {chosen && <FromTemplate key={chosen.key} template={chosen} onClose={() => setChosen(null)} />}
    </section>
  );
}

function FromTemplate({ template, onClose }: { template: ReportTemplate; onClose: () => void }) {
  const back = useOpener();
  const made = useMade();
  const [name, setName] = useState(template.name);
  const [scheduled, setScheduled] = useState(true);
  const make = useMutation({ mutationFn: () => reportsApi.fromTemplate({ template: template.key, name: name.trim(), scheduled }), onSuccess: ({ report }) => made(report) });
  const fields = isApiError(make.error) ? make.error.fieldErrors : {};
  return (
    <Dialog open onOpenChange={(open) => !open && !make.isPending && onClose()}>
      <DialogContent className="sm:max-w-md" onCloseAutoFocus={back} data-testid="report-template-dialog">
        <form
          noValidate
          className="grid gap-4"
          onSubmit={(e) => {
            e.preventDefault();
            if (name.trim()) make.mutate();
          }}
        >
          <DialogHeader>
            <DialogTitle>{template.name}</DialogTitle>
            <DialogDescription>{template.description}</DialogDescription>
          </DialogHeader>
          <FormField label="Name" error={name.trim() ? (fields.name ?? null) : "Give it a name."}>
            {(c) => <Input {...c} value={name} maxLength={NAME_MAX} dir="auto" onChange={(e) => setName(e.target.value)} />}
          </FormField>
          <SwitchRow
            className="py-0"
            title="Make it by itself"
            description={scheduled ? `${scheduleText(template.schedule)}. You get a notification when one is there.` : "Only when you ask for it. You can turn this on later."}
            control={(c) => <Switch {...c} checked={scheduled} onCheckedChange={setScheduled} />}
          />
          {make.isError && !fields.name && (
            <p role="alert" className="text-sm text-destructive">
              {errorMessage(make.error, "Couldn’t make the report.")}
            </p>
          )}
          <DialogFooter>
            <Button type="button" variant="outline" onClick={onClose} disabled={make.isPending}>
              Cancel
            </Button>
            <Button type="submit" disabled={make.isPending || !name.trim()} data-testid="report-template-make">
              {make.isPending ? "Making it…" : "Make the report"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

// --- from widgets, or a dashboard -----------------------------------------------------------------------------------------

const CHOOSE = "widgets";
/** What a report without a period is about until it has a schedule. */
const BEFORE = { period: { preset: "last_30" }, compare: null, filters: null } as const;

export function NewReport({ onClose }: { onClose: () => void }) {
  const back = useOpener();
  const made = useMade();
  const dashboards = useDashboards();
  const [name, setName] = useState("");
  const [from, setFrom] = useState(CHOOSE);
  const [tried, setTried] = useState(false);
  const [building, setBuilding] = useState(false);
  const usable = dashboards.data?.items.filter((d) => d.widgets > 0) ?? [];
  const make = useMutation({
    mutationFn: async (widget: Widget | null) => {
      const config = widget ? { widgets: [{ ...widget, id: freshId({ sections: [] }) }] } : reportOf((await dashboardsApi.get(from)).config);
      return reportsApi.create({ name: name.trim(), config });
    },
    onSuccess: (report, widget) => {
      // Somebody who chooses widgets goes on choosing them.
      if (widget) useDrafts.getState().begin({ id: report.id, version: report.version, config: asPage(report.config) });
      made(report);
    },
    onError: () => setBuilding(false),
  });
  const fields = isApiError(make.error) ? make.error.fieldErrors : {};
  if (building) return <WidgetBuilder frame={BEFORE} what="report" onClose={() => setBuilding(false)} onDone={(widget) => make.mutate(widget)} />;
  return (
    <Dialog open onOpenChange={(open) => !open && !make.isPending && onClose()}>
      <DialogContent className="sm:max-w-md" onCloseAutoFocus={back} data-testid="report-new-dialog">
        <form
          noValidate
          className="grid gap-4"
          onSubmit={(e) => {
            e.preventDefault();
            setTried(true);
            if (!name.trim()) return;
            if (from === CHOOSE) setBuilding(true);
            else make.mutate(null);
          }}
        >
          <DialogHeader>
            <DialogTitle>New report</DialogTitle>
            <DialogDescription>You say afterwards when it’s made and who gets it.</DialogDescription>
          </DialogHeader>
          <FormField label="Name" error={tried && !name.trim() ? "Give it a name." : (fields.name ?? null)}>
            {(c) => <Input {...c} value={name} maxLength={NAME_MAX} autoFocus dir="auto" onChange={(e) => setName(e.target.value)} />}
          </FormField>
          <FormField label="What is in it" error={null} hint={from === CHOOSE ? "You choose the first widget next, and add more after that." : "What the dashboard shows now. Later changes to the dashboard don’t change the report."}>
            {(c) => (
              <Select value={from} onValueChange={setFrom}>
                <SelectTrigger {...c} className="w-full min-w-0">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value={CHOOSE}>Widgets I choose</SelectItem>
                  {usable.length > 0 && (
                    <SelectGroup>
                      <SelectLabel>The same as a dashboard</SelectLabel>
                      {usable.map((d) => (
                        <SelectItem key={d.id} value={d.id}>
                          {d.name}
                        </SelectItem>
                      ))}
                    </SelectGroup>
                  )}
                </SelectContent>
              </Select>
            )}
          </FormField>
          {make.isError && !fields.name && (
            <p role="alert" className="text-sm text-destructive">
              {errorMessage(make.error, "Couldn’t make the report.")}
            </p>
          )}
          <DialogFooter>
            <Button type="button" variant="outline" onClick={onClose} disabled={make.isPending}>
              Cancel
            </Button>
            <Button type="submit" disabled={make.isPending} data-testid="report-new-next">
              {make.isPending ? "Making it…" : from === CHOOSE ? "Choose a widget" : "Make the report"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

// --- automations ----------------------------------------------------------------------------------------------------------

/** Flow's templates that work with Insights. Nothing here when there are none, or Flow is off. */
export function FlowTemplates() {
  const user = useCurrentUser();
  const templates = useQuery({ queryKey: flowKeys.templates, queryFn: flowApi.templates, staleTime: 5 * 60_000, retry: false, enabled: canUseFlow(user) });
  const items = templates.data?.items.filter((t) => t.tags.includes("insights") && t.compatible !== false) ?? [];
  if (items.length === 0) return null;
  return (
    <section aria-labelledby="report-flow" className="grid min-w-0 gap-3" data-testid="report-flow-templates">
      <div className="grid gap-0.5">
        <h3 id="report-flow" className="text-base font-semibold tracking-tight">
          Do something with the numbers
        </h3>
        <p className="text-sm text-pretty text-muted-foreground">These workflow templates use a report or a number from it, for example to make a playlist or to tell you something changed.</p>
      </div>
      <ul className="grid gap-2 text-sm">
        {items.map((t) => (
          <li key={t.id} className="grid gap-0.5">
            <p className="font-medium">{t.name}</p>
            {t.description && <p className="text-pretty text-muted-foreground">{t.description}</p>}
          </li>
        ))}
      </ul>
      <Button asChild variant="outline" size="sm" className="justify-self-start">
        <Link href="/flow/templates?q=insights">Open them in Flow</Link>
      </Button>
    </section>
  );
}
