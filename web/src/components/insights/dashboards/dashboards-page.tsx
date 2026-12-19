"use client";

/**
 * Sonara Insights (Phase 43, 58.35): `/insights/dashboards`: goes to the one that opens first, or lists them all
 * (`?all=1`) with the templates to start from.
 */
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { ChartLine, EllipsisVertical, FileUp, HardDrive, LayoutDashboard, Library, type LucideIcon, Plus, Server, Sparkles, Users, AudioWaveform } from "lucide-react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useEffect, useState } from "react";
import { toast } from "sonner";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { EmptyState, ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { errorMessage } from "@/lib/api/errors";
import { insightsKeys } from "@/lib/insights/keys";
import { keepPeriod } from "@/lib/insights/period";
import { useInsightsStatus } from "@/lib/insights/use-insights";
import { dashboardsApi } from "@/lib/insights/w4/api";
import { draftChanged, useDrafts } from "@/lib/insights/w4/drafts";
import type { DashboardList, DashboardSummary, DashboardTemplate } from "@/lib/insights/w4/types";
import { keepDashboard, useDashboards, useDashboardTemplates } from "@/lib/insights/w4/use-dashboards";
import { formatRelativeTime } from "@/lib/utils/format";
import { ImportDialog } from "../import-dialog";
import { Note } from "../parts";
import { DashboardDialogs, type DashboardDoing, DashboardMenuItems, NameForm } from "./dashboard-actions";

const ICONS: Record<string, LucideIcon> = { "chart-line": ChartLine, sparkles: Sparkles, users: Users, "audio-waveform": AudioWaveform, library: Library, "hard-drive": HardDrive, server: Server };

export const dashboardHref = (id: string, search = "") => `/insights/dashboards/${id}${search}`;

export function DashboardsPage() {
  const params = useSearchParams();
  const router = useRouter();
  const list = useDashboards();
  const first = params.get("all") ? undefined : list.data?.items.find((d) => d.is_default);
  const target = first && dashboardHref(first.id, keepPeriod(params));
  useEffect(() => {
    if (target) router.replace(target);
  }, [router, target]);
  if (list.isPending || target)
    return (
      <LoadingRegion label="Loading your dashboards">
        <ListSkeleton rows={4} />
      </LoadingRegion>
    );
  if (list.isError) return <ErrorState error={list.error} title="Couldn’t load your dashboards" onRetry={() => void list.refetch()} />;
  return <All list={list.data} />;
}

function All({ list }: { list: DashboardList }) {
  const client = useQueryClient();
  const router = useRouter();
  const canCreate = useInsightsStatus().data?.can_create ?? false;
  const [naming, setNaming] = useState(false);
  const [importing, setImporting] = useState(false);
  const [doing, setDoing] = useState<DashboardDoing | null>(null);
  const { items, limit } = list;
  const full = items.length >= limit;
  const create = useMutation({
    mutationFn: (value: { name: string; description: string }) => dashboardsApi.create({ ...value, config: { sections: [{ title: "", widgets: [] }] } }),
    onSuccess: (made) => {
      keepDashboard(client, made);
      useDrafts.getState().begin(made);
      router.push(dashboardHref(made.id));
    },
  });
  return (
    <div className="grid min-w-0 gap-8" data-testid="dashboards-page">
      <section aria-labelledby="dashboards-title" className="grid min-w-0 gap-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <h2 id="dashboards-title" className="text-xl font-semibold tracking-tight">
            Dashboards
          </h2>
          {canCreate && (
            <div className="flex flex-wrap gap-2">
              <Button variant="outline" onClick={() => setImporting(true)} disabled={full} data-testid="dashboards-import">
                <FileUp aria-hidden /> Import
              </Button>
              <Button onClick={() => setNaming(true)} disabled={full} data-testid="dashboards-new">
                <Plus aria-hidden /> New dashboard
              </Button>
            </div>
          )}
        </div>
        {full && <Note>You have as many dashboards as this server allows ({limit}). Delete one to make another.</Note>}
        {items.length === 0 ? (
          <EmptyState icon={LayoutDashboard} title="No dashboards yet" description={canCreate ? "Start from one of these, or make an empty one and add what you want to see." : "Making dashboards needs the insights.use permission."} />
        ) : (
          <ul className="grid gap-1" data-testid="dashboards-list">
            {items.map((d, i) => (
              <Row key={d.id} dashboard={d} canCreate={canCreate} previous={items[i - 1]?.id} next={items[i + 1]?.id} items={items} start={setDoing} />
            ))}
          </ul>
        )}
      </section>
      {canCreate && <Templates full={full} />}
      {naming && <NameForm title="New dashboard" text="It starts empty. You add widgets next." button="Make it" busy={create.isPending} error={create.error} onSubmit={(v) => create.mutate(v)} onClose={() => setNaming(false)} />}
      {importing && (
        <ImportDialog
          what="dashboard"
          send={async (ask) => {
            const { dashboard, review } = await dashboardsApi.importFile(ask);
            if (dashboard) {
              keepDashboard(client, dashboard);
              router.push(dashboardHref(dashboard.id));
            }
            return review;
          }}
          onMade={() => {
            setImporting(false);
            toast.success("Imported");
          }}
          onClose={() => setImporting(false)}
        />
      )}
      <DashboardDialogs doing={doing} onClose={() => setDoing(null)} />
    </div>
  );
}

function Row({ dashboard: d, canCreate, previous, next, items, start }: { dashboard: DashboardSummary; canCreate: boolean; previous?: string; next?: string; items: readonly DashboardSummary[]; start: (doing: DashboardDoing) => void }) {
  const client = useQueryClient();
  const draft = useDrafts((s) => s.drafts[d.id]);
  const order = useMutation({
    mutationFn: (other: string) => {
      const ids = items.map((i) => i.id);
      const [a, b] = [ids.indexOf(d.id), ids.indexOf(other)];
      [ids[a], ids[b]] = [ids[b], ids[a]];
      return dashboardsApi.order(ids);
    },
    onSuccess: (list) => client.setQueryData(insightsKeys.dashboards, list),
    onError: (error) => toast.error(errorMessage(error, "Couldn’t change the order.")),
  });
  const Icon = ICONS[d.icon ?? ""] ?? LayoutDashboard;
  return (
    <li className="flex min-w-0 items-center gap-3 rounded-xl px-2 py-2 hover:bg-accent/50" data-testid="dashboard-row">
      <span className="grid size-9 shrink-0 place-items-center rounded-lg bg-muted text-muted-foreground">
        <Icon className="size-4.5" aria-hidden />
      </span>
      <div className="grid min-w-0 flex-1 gap-0.5">
        <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
          <Link href={dashboardHref(d.id)} className="min-w-0 rounded-sm text-sm font-medium break-words outline-none hover:underline focus-visible:ring-2 focus-visible:ring-ring" dir="auto">
            {d.name}
          </Link>
          {d.is_default && <Badge variant="secondary">Opens first</Badge>}
          {d.administrative && <Badge variant="outline">Administrative</Badge>}
          {draftChanged(draft) && <Badge variant="outline">Changes not saved</Badge>}
        </div>
        <p className="text-xs text-pretty text-muted-foreground">
          {d.description && <span dir="auto">{d.description} </span>}
          {d.widgets === 1 ? "1 widget" : `${d.widgets} widgets`}, changed {formatRelativeTime(d.updated_at)}
        </p>
      </div>
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <Button variant="ghost" size="icon" aria-label={`More about “${d.name}”`}>
            <EllipsisVertical aria-hidden />
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end" className="w-56">
          <DropdownMenuItem asChild>
            <Link href={dashboardHref(d.id)}>Open</Link>
          </DropdownMenuItem>
          {canCreate && items.length > 1 && (
            <>
              <DropdownMenuSeparator />
              <DropdownMenuItem disabled={!previous || order.isPending} onSelect={() => previous && order.mutate(previous)}>
                Move up
              </DropdownMenuItem>
              <DropdownMenuItem disabled={!next || order.isPending} onSelect={() => next && order.mutate(next)}>
                Move down
              </DropdownMenuItem>
            </>
          )}
          <DashboardMenuItems dashboard={d} canCreate={canCreate} start={start} />
        </DropdownMenuContent>
      </DropdownMenu>
    </li>
  );
}

/** "Top artists, Top tracks and 3 more". */
export const someOf = (titles: readonly string[], most = 4) => (titles.length <= most + 1 ? titles.join(", ") : `${titles.slice(0, most).join(", ")} and ${titles.length - most} more`);

function Templates({ full }: { full: boolean }) {
  const client = useQueryClient();
  const router = useRouter();
  const templates = useDashboardTemplates();
  const make = useMutation({
    mutationFn: (template: DashboardTemplate) => dashboardsApi.fromTemplate(template.key),
    onSuccess: ({ dashboard }) => {
      keepDashboard(client, dashboard);
      router.push(dashboardHref(dashboard.id));
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t make the dashboard.")),
  });
  const usable = templates.data?.filter((t) => t.available) ?? [];
  const later = templates.data?.filter((t) => !t.available) ?? [];
  return (
    <section aria-labelledby="dashboard-templates" className="grid min-w-0 gap-3">
      <div className="grid gap-0.5">
        <h3 id="dashboard-templates" className="text-base font-semibold tracking-tight">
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
          <ul className="grid gap-2" data-testid="dashboard-templates">
            {usable.map((t) => {
              const Icon = ICONS[t.icon] ?? LayoutDashboard;
              return (
                <li key={t.key} className="flex min-w-0 flex-wrap items-start gap-3 rounded-xl border p-3 sm:flex-nowrap">
                  <Icon className="mt-0.5 size-4.5 shrink-0 text-muted-foreground" aria-hidden />
                  <div className="grid min-w-0 flex-1 gap-1">
                    <p className="text-sm font-medium">{t.name}</p>
                    <p className="text-sm text-pretty text-muted-foreground">{t.description}</p>
                    <p className="text-xs text-pretty text-muted-foreground">{someOf(t.widgets)}</p>
                    {t.left_out.length > 0 && <LeftOutList items={t.left_out} />}
                  </div>
                  <Button variant="outline" size="sm" className="shrink-0" disabled={full || make.isPending} onClick={() => make.mutate(t)} aria-label={`Use “${t.name}”`} data-testid={`template-${t.key}`}>
                    {make.isPending && make.variables.key === t.key ? "Making it…" : "Use"}
                  </Button>
                </li>
              );
            })}
          </ul>
          {later.length > 0 && (
            <p className="text-sm text-pretty text-muted-foreground">
              Not possible here yet, because this server or your account has none of the data they show: {later.map((t) => t.name).join(", ")}.
            </p>
          )}
        </>
      )}
    </section>
  );
}

/** What a template has that this server or account can't show, with the reasons. */
export function LeftOutList({ items }: { items: readonly { title: string; reason: string }[] }) {
  return (
    <details className="text-xs text-muted-foreground">
      <summary className="flex min-h-6 w-fit cursor-pointer items-center rounded-sm outline-none select-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring">Without {items.length === 1 ? `“${items[0].title}”` : `${items.length} parts that aren’t possible here`}</summary>
      <ul className="mt-1 grid list-disc gap-1 pl-5">
        {items.map((l) => (
          <li key={l.title}>
            {l.title}: {l.reason}
          </li>
        ))}
      </ul>
    </details>
  );
}
