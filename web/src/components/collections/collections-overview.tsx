"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowDown, ArrowUp, Award, CalendarClock, CheckCircle2, LayoutGrid, Loader2, Pin, PinOff, Upload } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { workspaceApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { kindLabel } from "@/lib/collections/labels";
import { COLLECTION_SECTIONS } from "@/lib/collections/nav";
import { COUNTERS, experienceApi, experienceKeys, moveWidget, visibleWidgets, WIDGET_LABELS, WIDGETS, type Overview, type WidgetId } from "@/lib/collections/experience";
import { JOB_LABELS } from "@/lib/collections/job-labels";
import { visibleWatchSections } from "@/lib/watch/nav";
import { CollectionImportDialog } from "./collection-import-dialog";

const LINKS_ALWAYS = new Set(["/downloads", "/library/missing-originals"]);

/** A counter links to its page only when that page exists (sections that work, plus pages outside Collections:
 * monitored artists and releases are in the Watch center since Phase 37). */
function counterHref(href: string | undefined, canDownload: boolean, watchPages: readonly string[]): string | undefined {
  if (!href) return undefined;
  if (href === "/downloads") return canDownload ? href : undefined;
  if (LINKS_ALWAYS.has(href) || COLLECTION_SECTIONS.some((s) => s.href === href) || watchPages.includes(href)) return href;
  return undefined;
}

function Counters({ overview }: { overview: Overview }) {
  const user = useCurrentUser();
  const canDownload = hasPermission(user, "acquisition.request");
  const watchPages = visibleWatchSections(user).map((s) => s.href);
  return (
    <section aria-labelledby="collections-counters" className="grid min-w-0 gap-2" data-testid="collections-counters">
      <h3 id="collections-counters" className="text-base font-semibold">
        Numbers
      </h3>
      <ul className="grid grid-cols-1 gap-2 min-[360px]:grid-cols-2 md:grid-cols-3 xl:grid-cols-4">
        {COUNTERS.map((counter) => {
          const value = overview.counts[counter.key];
          const href = counterHref(counter.href, canDownload, watchPages);
          const number = typeof value === "number" ? value.toLocaleString("en-US") : null;
          const body = (
            <>
              <span className="text-sm text-muted-foreground">{counter.label}</span>
              <span className="text-2xl font-semibold tabular-nums" data-testid={`counter-${counter.key}`}>
                {number ?? "—"}
              </span>
              <span className="text-xs text-muted-foreground">
                {number === null
                  ? counter.key === "complete_albums" || counter.key === "incomplete_albums"
                    ? "Hidden for accounts with content restrictions"
                    : "Not available on this server yet"
                  : counter.library
                    ? "Whole library"
                    : "Your collections"}
              </span>
            </>
          );
          return (
            <li key={counter.key} className="min-w-0">
              {href ? (
                <Link href={href} className="grid min-h-24 gap-0.5 rounded-2xl border bg-card p-3 outline-none transition-colors hover:bg-accent/50 focus-visible:ring-2 focus-visible:ring-ring">
                  {body}
                </Link>
              ) : (
                <div className="grid min-h-24 gap-0.5 rounded-2xl border bg-card p-3">{body}</div>
              )}
            </li>
          );
        })}
      </ul>
    </section>
  );
}

function shortDate(value: string): string {
  return new Date(value).toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric" });
}

function RecentlyCompleted({ overview }: { overview: Overview }) {
  return (
    <section aria-labelledby="collections-completed" className="grid min-w-0 gap-2 rounded-2xl border bg-card p-4" data-testid="widget-recently_completed">
      <h3 id="collections-completed" className="flex items-center gap-2 text-base font-semibold">
        <CheckCircle2 className="size-4 text-muted-foreground" aria-hidden /> Recently completed
      </h3>
      {overview.recently_completed.length === 0 ? (
        <p className="text-sm text-muted-foreground">No collection was completed in the last 30 days.</p>
      ) : (
        <ul className="grid gap-1.5">
          {overview.recently_completed.map((c) => (
            <li key={c.id} className="flex flex-wrap items-baseline justify-between gap-x-3 text-sm">
              <Link href={`/collections/${c.id}`} className="min-w-0 truncate font-medium underline underline-offset-4">
                {c.name}
              </Link>
              <span className="text-xs text-muted-foreground">
                {kindLabel(c.kind)} · {c.satisfied.toLocaleString("en-US")} recordings · {shortDate(c.completed_at)}
              </span>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

function RecentlyDiscovered({ overview }: { overview: Overview }) {
  return (
    <section aria-labelledby="collections-discovered" className="grid min-w-0 gap-2 rounded-2xl border bg-card p-4" data-testid="widget-recently_discovered">
      <h3 id="collections-discovered" className="flex items-center gap-2 text-base font-semibold">
        <CalendarClock className="size-4 text-muted-foreground" aria-hidden /> Recently discovered releases
      </h3>
      {overview.recently_discovered.length === 0 ? (
        <p className="text-sm text-muted-foreground">Releases of artists you follow appear here when Sonara’s catalog learns about them.</p>
      ) : (
        <ul className="grid gap-1.5">
          {overview.recently_discovered.map((r) => (
            <li key={r.id} className="flex flex-wrap items-baseline justify-between gap-x-3 text-sm">
              <span className="min-w-0">
                <span className="font-medium">{r.title}</span>
                {r.artist && <span className="text-muted-foreground"> · {r.artist}</span>}
              </span>
              <span className="flex items-center gap-2 text-xs text-muted-foreground">
                {r.release_type && <span className="capitalize">{r.release_type}</span>}
                {r.release_date && <span>{r.release_date}</span>}
                {r.upcoming && <ToneBadge tone="neutral">Upcoming</ToneBadge>}
              </span>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

function ActiveJobs({ overview }: { overview: Overview }) {
  return (
    <section aria-labelledby="collections-jobs" className="grid min-w-0 gap-2 rounded-2xl border bg-card p-4" data-testid="widget-active_jobs">
      <h3 id="collections-jobs" className="flex items-center gap-2 text-base font-semibold">
        <Loader2 className="size-4 text-muted-foreground" aria-hidden /> Work in progress
      </h3>
      {overview.active_jobs.length === 0 ? (
        <p className="text-sm text-muted-foreground">Nothing is running for your collections.</p>
      ) : (
        <ul className="grid gap-1.5">
          {overview.active_jobs.map((j) => (
            <li key={j.id} className="flex flex-wrap items-baseline justify-between gap-x-3 text-sm">
              <span className="min-w-0">
                {JOB_LABELS[j.kind] ?? j.kind}
                {j.collection && j.collection_id && (
                  <>
                    {" · "}
                    <Link href={`/collections/${j.collection_id}`} className="underline underline-offset-4">
                      {j.collection}
                    </Link>
                  </>
                )}
              </span>
              <span className="text-xs tabular-nums text-muted-foreground">
                {j.state === "ready" ? "Waiting for you" : j.progress !== null ? `${Math.round(j.progress * 100)} %` : j.state === "queued" ? "Queued" : "Running"}
              </span>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

export function MilestoneList({ items, empty }: { items: Overview["milestones"]; empty?: string }) {
  if (items.length === 0) return <p className="text-sm text-muted-foreground">{empty ?? "Milestones appear as you complete albums and discographies."}</p>;
  return (
    <ul className="grid gap-2">
      {items.map((m) => (
        <li key={m.code} className="flex items-start gap-2 text-sm" data-testid={`milestone-${m.code}`}>
          <Award className="mt-0.5 size-4 shrink-0 text-muted-foreground" aria-hidden />
          <span className="grid min-w-0 gap-0.5">
            <span className="font-medium">{m.title}</span>
            <span className="text-xs text-muted-foreground">
              {m.ongoing && typeof m.details.days === "number"
                ? `${m.name ?? "An artist"}, monitored for ${m.details.days} days`
                : [m.name, shortDate(m.achieved_at)].filter(Boolean).join(" · ")}
            </span>
          </span>
        </li>
      ))}
    </ul>
  );
}

function Milestones({ overview }: { overview: Overview }) {
  return (
    <section aria-labelledby="collections-milestones" className="grid min-w-0 gap-2 rounded-2xl border bg-card p-4" data-testid="widget-milestones">
      <h3 id="collections-milestones" className="flex items-center gap-2 text-base font-semibold">
        <Award className="size-4 text-muted-foreground" aria-hidden /> Milestones
      </h3>
      <MilestoneList items={overview.milestones} />
    </section>
  );
}

function CustomizeDialog({ overview, open, onOpenChange }: { overview: Overview; open: boolean; onOpenChange: (open: boolean) => void }) {
  const queryClient = useQueryClient();
  const [order, setOrder] = useState<WidgetId[]>(() => moveWidget(overview.widgets.widgets, WIDGETS[0], -1));
  const [hidden, setHidden] = useState<Set<WidgetId>>(() => new Set(overview.widgets.hidden));
  const save = useMutation({
    mutationFn: () => experienceApi.setWidgets({ widgets: order, hidden: order.filter((w) => hidden.has(w)) }),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: experienceKeys.overview });
      toast.success("Overview saved");
      onOpenChange(false);
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t save the overview.")),
  });
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-md" data-testid="widgets-dialog">
        <DialogHeader>
          <DialogTitle>Customize the overview</DialogTitle>
          <DialogDescription>Choose what the overview shows and in which order. It’s saved for your account.</DialogDescription>
        </DialogHeader>
        <ul className="grid gap-1.5">
          {order.map((id, index) => (
            <li key={id} className="flex items-center gap-2 rounded-xl border p-2">
              <Checkbox
                id={`widget-${id}`}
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
              <label htmlFor={`widget-${id}`} className="min-w-0 flex-1 text-sm">
                {WIDGET_LABELS[id]}
              </label>
              <Button type="button" variant="ghost" size="icon-sm" aria-label={`Move ${WIDGET_LABELS[id]} up`} disabled={index === 0} onClick={() => setOrder((o) => moveWidget(o, id, -1))}>
                <ArrowUp aria-hidden />
              </Button>
              <Button
                type="button"
                variant="ghost"
                size="icon-sm"
                aria-label={`Move ${WIDGET_LABELS[id]} down`}
                disabled={index === order.length - 1}
                onClick={() => setOrder((o) => moveWidget(o, id, 1))}
              >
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

/** Pin the Collections center to the sidebar (`page:collections`), or unpin it. */
function PinButton({ pinned }: { pinned: boolean }) {
  const queryClient = useQueryClient();
  const toggle = useMutation({
    mutationFn: async () => {
      if (pinned) return workspaceApi.unpin("page:collections");
      await workspaceApi.addItem("page:collections");
      return workspaceApi.pin("page:collections");
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: experienceKeys.overview });
      void queryClient.invalidateQueries({ queryKey: ["me", "library"] });
      toast.success(pinned ? "Collections unpinned from the sidebar" : "Collections pinned to the sidebar");
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t change the sidebar.")),
  });
  return (
    <Button variant="outline" onClick={() => toggle.mutate()} disabled={toggle.isPending} data-testid="collections-pin">
      {pinned ? <PinOff aria-hidden /> : <Pin aria-hidden />} {pinned ? "Unpin from sidebar" : "Pin to sidebar"}
    </Button>
  );
}

const SECTIONS: Record<WidgetId, (props: { overview: Overview }) => React.ReactNode> = {
  counters: Counters,
  recently_completed: RecentlyCompleted,
  recently_discovered: RecentlyDiscovered,
  active_jobs: ActiveJobs,
  milestones: Milestones,
};

/** `/collections`: the Collections dashboard (§51.25): numbers, recent activity, milestones, configurable widgets. */
export function CollectionsOverview() {
  const [customizing, setCustomizing] = useState(false);
  const [importing, setImporting] = useState(false);
  const overview = useQuery({ queryKey: experienceKeys.overview, queryFn: experienceApi.overview });
  if (overview.isPending) return <ListSkeleton rows={4} />;
  if (overview.isError) return <ErrorState error={overview.error} title="Couldn’t load the overview" onRetry={() => void overview.refetch()} />;
  const data = overview.data;
  const shown = visibleWidgets(data.widgets);
  const cards = shown.filter((w) => w !== "counters");
  return (
    <div className="grid min-w-0 gap-4" data-testid="collections-overview">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 className="text-xl font-semibold">Overview</h2>
        <div className="flex flex-wrap gap-2">
          <Button variant="outline" onClick={() => setImporting(true)} data-testid="collections-import">
            <Upload aria-hidden /> Import
          </Button>
          <Button variant="outline" onClick={() => setCustomizing(true)} data-testid="collections-customize">
            <LayoutGrid aria-hidden /> Customize
          </Button>
          <PinButton pinned={data.pinned} />
        </div>
      </div>
      {shown.length === 0 && <EmptyState icon={LayoutGrid} title="Every widget is hidden" description="Choose Customize to show some again." />}
      {shown.includes("counters") && shown.indexOf("counters") === 0 && <Counters overview={data} />}
      {cards.length > 0 && (
        <div className="grid min-w-0 gap-3 lg:grid-cols-2">
          {cards.map((id) => {
            const Section = SECTIONS[id];
            return <Section key={id} overview={data} />;
          })}
        </div>
      )}
      {shown.includes("counters") && shown.indexOf("counters") !== 0 && <Counters overview={data} />}
      {customizing && <CustomizeDialog overview={data} open={customizing} onOpenChange={setCustomizing} />}
      <CollectionImportDialog open={importing} onOpenChange={setImporting} />
    </div>
  );
}
