"use client";

/**
 * Sonara Watch (Phase 37), WX: the Watch center's Overview (`/watch`, §53.33). The metrics come from the parts that
 * own them (`GET /watch/overview`); a metric whose part isn't built on this server is never shown as a zero, it's
 * named as not available. The person chooses and orders the widgets (the `watch_dashboard` panel), can pin Watch to
 * the sidebar (`page:watch`), and gets quick links to every page that works. A server that checks no catalog says so.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowDown, ArrowUp, ChevronRight, LayoutGrid, Pin, PinOff } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { workspaceApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { centerApi, centerKeys, METRIC_LINKS, metricText, moveMetric, orderedMetrics, shownMetrics, type WatchOverview } from "@/lib/watch/center";
import { visibleWatchSections, type WatchPageKey } from "@/lib/watch/nav";
import { WATCH_METRIC_LABELS, type WatchMetric } from "@/lib/watch/types";
import { CatalogNotice } from "./center/shared";

function metricHref(metric: WatchMetric, user: ReturnType<typeof useCurrentUser>, pages: ReadonlySet<WatchPageKey>): string | null {
  const link = METRIC_LINKS[metric];
  if (!link) return null;
  if (link.permission && !hasPermission(user, link.permission)) return null;
  if (link.page && !pages.has(link.page)) return null;
  return link.href;
}

function Metrics({ overview, pages }: { overview: WatchOverview; pages: ReadonlySet<WatchPageKey> }) {
  const user = useCurrentUser();
  const shown = shownMetrics(overview);
  return (
    <section aria-labelledby="watch-metrics-title" className="grid min-w-0 gap-2" data-testid="watch-metrics">
      <h3 id="watch-metrics-title" className="sr-only">
        Numbers
      </h3>
      {shown.length === 0 ? (
        <EmptyState icon={LayoutGrid} title="Every number is hidden" description="Choose Customize to show some again." />
      ) : (
        <ul className="grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-4">
          {shown.map((metric) => {
            const href = metricHref(metric, user, pages);
            const body = (
              <>
                <span className="text-2xl font-semibold tabular-nums">{metricText(overview.metrics[metric])}</span>
                <span className="text-sm text-muted-foreground">{WATCH_METRIC_LABELS[metric]}</span>
              </>
            );
            return (
              <li key={metric} data-testid={`watch-metric-${metric}`}>
                {href ? (
                  <Link href={href} className="grid min-h-24 content-start gap-0.5 rounded-2xl border bg-card p-3 outline-none transition-colors hover:bg-accent/50 focus-visible:ring-2 focus-visible:ring-ring">
                    {body}
                  </Link>
                ) : (
                  <div className="grid min-h-24 content-start gap-0.5 rounded-2xl border bg-card p-3">{body}</div>
                )}
              </li>
            );
          })}
        </ul>
      )}
      {overview.unavailable.length > 0 && (
        <p className="text-sm text-muted-foreground" data-testid="watch-metrics-unavailable">
          Not available on this server yet: {overview.unavailable.map((m) => WATCH_METRIC_LABELS[m] ?? m).join(", ")}. They appear once the parts of Watch that count them are installed.
        </p>
      )}
    </section>
  );
}

function QuickLinks({ pages }: { pages: ReadonlySet<WatchPageKey> }) {
  const user = useCurrentUser();
  const sections = visibleWatchSections(user).filter((s) => s.key !== "overview" && pages.has(s.key));
  if (sections.length === 0) return null;
  return (
    <section aria-labelledby="watch-pages-title" className="grid min-w-0 gap-2">
      <h3 id="watch-pages-title" className="text-base font-semibold">
        Pages
      </h3>
      <ul className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3" data-testid="watch-pages">
        {sections.map((s) => (
          <li key={s.key}>
            <Link href={s.href} className="flex min-w-0 items-center gap-3 rounded-2xl border bg-card p-4 font-medium outline-none transition-colors hover:bg-accent/40 focus-visible:ring-2 focus-visible:ring-ring">
              <span className="min-w-0 flex-1">{s.label}</span>
              <ChevronRight className="size-4 text-muted-foreground" aria-hidden />
            </Link>
          </li>
        ))}
      </ul>
    </section>
  );
}

function CustomizeDialog({ overview, open, onOpenChange }: { overview: WatchOverview; open: boolean; onOpenChange: (open: boolean) => void }) {
  const queryClient = useQueryClient();
  const [order, setOrder] = useState<WatchMetric[]>(() => orderedMetrics(overview.widgets));
  const [hidden, setHidden] = useState<Set<WatchMetric>>(() => new Set(overview.widgets.hidden));
  const unavailable = new Set(overview.unavailable);
  const save = useMutation({
    mutationFn: () => centerApi.setWidgets({ widgets: order, hidden: order.filter((w) => hidden.has(w)) }),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: centerKeys.overview });
      toast.success("Overview saved");
      onOpenChange(false);
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t save the overview.")),
  });
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-md" data-testid="watch-widgets-dialog">
        <DialogHeader>
          <DialogTitle>Customize the overview</DialogTitle>
          <DialogDescription>Choose which numbers the overview shows and in which order. It’s saved for your account.</DialogDescription>
        </DialogHeader>
        <ul className="grid gap-1.5">
          {order.map((id, index) => (
            <li key={id} className="flex items-center gap-2 rounded-xl border p-2">
              <Checkbox
                id={`watch-widget-${id}`}
                checked={!hidden.has(id)}
                onCheckedChange={(checked) =>
                  setHidden((prev) => {
                    const next = new Set(prev);
                    if (checked) next.delete(id);
                    else next.add(id);
                    return next;
                  })
                }
              />
              <label htmlFor={`watch-widget-${id}`} className="grid min-w-0 flex-1 text-sm">
                {WATCH_METRIC_LABELS[id]}
                {unavailable.has(id) && <span className="text-xs text-muted-foreground">Not available on this server yet</span>}
              </label>
              <Button type="button" variant="ghost" size="icon-sm" aria-label={`Move ${WATCH_METRIC_LABELS[id]} up`} disabled={index === 0} onClick={() => setOrder((o) => moveMetric(o, id, -1))}>
                <ArrowUp aria-hidden />
              </Button>
              <Button type="button" variant="ghost" size="icon-sm" aria-label={`Move ${WATCH_METRIC_LABELS[id]} down`} disabled={index === order.length - 1} onClick={() => setOrder((o) => moveMetric(o, id, 1))}>
                <ArrowDown aria-hidden />
              </Button>
            </li>
          ))}
        </ul>
        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)} disabled={save.isPending}>
            Cancel
          </Button>
          <Button onClick={() => save.mutate()} disabled={save.isPending}>
            {save.isPending ? "Saving…" : "Save"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

/** Pin Watch to the sidebar (`page:watch`), or unpin it. */
function PinButton({ pinned }: { pinned: boolean }) {
  const queryClient = useQueryClient();
  const toggle = useMutation({
    mutationFn: async () => {
      if (pinned) return workspaceApi.unpin("page:watch");
      await workspaceApi.addItem("page:watch");
      return workspaceApi.pin("page:watch");
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: centerKeys.overview });
      void queryClient.invalidateQueries({ queryKey: ["me", "library"] });
      toast.success(pinned ? "Watch unpinned from the sidebar" : "Watch pinned to the sidebar");
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t change the sidebar.")),
  });
  return (
    <Button variant="outline" onClick={() => toggle.mutate()} disabled={toggle.isPending} data-testid="watch-pin">
      {pinned ? <PinOff aria-hidden /> : <Pin aria-hidden />} {pinned ? "Unpin from sidebar" : "Pin to sidebar"}
    </Button>
  );
}

export function WatchHome() {
  const [customizing, setCustomizing] = useState(false);
  const overview = useQuery({ queryKey: centerKeys.overview, queryFn: centerApi.overview });
  if (overview.isPending) return <ListSkeleton rows={4} />;
  if (overview.isError) return <ErrorState error={overview.error} title="Couldn’t load the overview" onRetry={() => void overview.refetch()} />;
  const data = overview.data;
  const pages = new Set<WatchPageKey>(data.pages);
  return (
    <div className="grid min-w-0 gap-5" data-testid="watch-overview">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 className="text-lg font-semibold tracking-tight">Overview</h2>
        <div className="flex flex-wrap gap-2">
          <Button variant="outline" onClick={() => setCustomizing(true)} data-testid="watch-customize">
            <LayoutGrid aria-hidden /> Customize
          </Button>
          <PinButton pinned={data.pinned} />
        </div>
      </div>
      <CatalogNotice catalog={data.catalog} />
      <Metrics overview={data} pages={pages} />
      <QuickLinks pages={pages} />
      {customizing && <CustomizeDialog overview={data} open={customizing} onOpenChange={setCustomizing} />}
    </div>
  );
}
