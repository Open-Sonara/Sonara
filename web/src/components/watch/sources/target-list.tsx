"use client";

/**
 * Sonara Watch (Phase 37), WS: a list of the person's monitoring targets of one kind, each with its state, when it was
 * checked, what it found, and pause, resume, check now and stop watching (archive: nothing acquired is removed).
 */
import { useInfiniteQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import type { LucideIcon } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage } from "@/lib/api/errors";
import { formatRelativeTime } from "@/lib/utils/format";
import { filtersText, matchesText, refreshText, sourcesApi, sourcesKeys } from "@/lib/watch/sources";
import { CONFIDENCE_LABELS, type ChangeEventView, type TargetKind, type TargetView } from "@/lib/watch/types";

const CHANGE_LABELS: Record<string, string> = {
  addition: "In the catalog",
  announcement: "Announcement",
  collaboration: "Credit",
  version: "Version",
  video: "Video",
};

function MatchRow({ event }: { event: ChangeEventView }) {
  const meta = [CHANGE_LABELS[event.change_type] ?? event.change_type.replace(/_/g, " "), event.is_new_release ? "New" : null, `found ${formatRelativeTime(event.observed_at)}`]
    .filter(Boolean)
    .join(" · ");
  return (
    <li className="flex flex-wrap items-center justify-between gap-2 py-2" data-testid="target-match">
      <div className="grid min-w-0 gap-0.5">
        <p className="truncate text-sm">{event.title ?? "Untitled"}</p>
        <p className="text-xs text-muted-foreground">{meta}</p>
      </div>
      {event.confidence === "unconfirmed" && <ToneBadge tone="warning">{CONFIDENCE_LABELS.unconfirmed}</ToneBadge>}
    </li>
  );
}

function Matches({ target }: { target: TargetView }) {
  const list = useInfiniteQuery({
    queryKey: sourcesKeys.matches(target.id),
    queryFn: ({ pageParam }) => sourcesApi.matches(target.id, { limit: 20, cursor: pageParam }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
  });
  const items = list.data?.pages.flatMap((p) => p.items) ?? [];
  if (list.isPending) return <ListSkeleton rows={2} />;
  if (list.isError) return <ErrorState error={list.error} title="Couldn’t load what it found" onRetry={() => void list.refetch()} />;
  if (items.length === 0) {
    const next = target.next_check_at ? ` The next check is ${formatRelativeTime(target.next_check_at)}.` : "";
    return <p className="py-2 text-sm text-muted-foreground">Nothing found yet.{next}</p>;
  }
  return (
    <div className="grid gap-2">
      <ul className="divide-y" aria-label={`What ${target.name} found`}>
        {items.map((e) => (
          <MatchRow key={e.id} event={e} />
        ))}
      </ul>
      {list.hasNextPage && (
        <Button variant="ghost" size="sm" className="justify-self-start" onClick={() => void list.fetchNextPage()} disabled={list.isFetchingNextPage}>
          {list.isFetchingNextPage ? "Loading…" : "Show more"}
        </Button>
      )}
    </div>
  );
}

function stateBadge(target: TargetView) {
  if (target.state === "paused") return <ToneBadge tone="warning">{target.paused_reason === "cap" ? "Paused: over your limit" : "Paused"}</ToneBadge>;
  if (target.last_error) return <ToneBadge tone="bad">Check failed</ToneBadge>;
  return null;
}

export function TargetRow({ target, kindLabel }: { target: TargetView; kindLabel?: string }) {
  const queryClient = useQueryClient();
  const [open, setOpen] = useState(false);
  const [stopping, setStopping] = useState(false);
  const changed = () => void queryClient.invalidateQueries({ queryKey: sourcesKeys.all });
  const fail = (fallback: string) => (e: unknown) => toast.error(errorMessage(e, fallback));
  const toggle = useMutation({
    mutationFn: () => (target.state === "paused" ? sourcesApi.resume(target.id) : sourcesApi.pause(target.id)),
    onSuccess: (t) => {
      changed();
      toast.success(t.state === "paused" ? `Paused ${t.name}. Nothing is checked until you resume it.` : `Resumed ${t.name}.`);
    },
    onError: fail("Couldn’t change it."),
  });
  const refresh = useMutation({
    mutationFn: () => sourcesApi.refresh(target.id),
    onSuccess: (r) => {
      changed();
      toast.success(refreshText(r));
    },
    onError: fail("Couldn’t ask for a check."),
  });
  const archive = useMutation({
    mutationFn: () => sourcesApi.archive(target.id),
    onSuccess: () => {
      changed();
      toast.success(`Stopped watching ${target.name}. Nothing you have is removed.`);
    },
    onError: fail("Couldn’t stop watching it."),
  });
  const details = filtersText(target);
  const checked = target.last_checked_at ? `Checked ${formatRelativeTime(target.last_checked_at)}` : "Not checked yet";
  const status = [checked, matchesText(target.matches)].filter(Boolean).join(" · ");
  return (
    <li className="grid gap-2 px-4 py-3" data-testid="watch-target">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="grid min-w-0 gap-0.5">
          <p className="truncate font-medium">{target.name}</p>
          {(kindLabel || details) && <p className="text-xs text-muted-foreground">{[kindLabel, details].filter(Boolean).join(" · ")}</p>}
          {target.url && <p className="text-xs break-all text-muted-foreground">{target.url}</p>}
          <p className="text-xs text-muted-foreground">{status}</p>
          {target.last_error && <p className="text-xs text-destructive">{target.last_error}</p>}
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {stateBadge(target)}
          <Button variant="outline" size="sm" className="h-8" aria-expanded={open} onClick={() => setOpen((o) => !o)}>
            {open ? "Hide matches" : "Matches"}
          </Button>
          <Button variant="outline" size="sm" className="h-8" disabled={target.state !== "active" || refresh.isPending} onClick={() => refresh.mutate()}>
            Check now
          </Button>
          <Button variant="outline" size="sm" className="h-8" disabled={toggle.isPending} onClick={() => toggle.mutate()}>
            {target.state === "paused" ? "Resume" : "Pause"}
          </Button>
          <Button variant="ghost" size="sm" className="h-8" aria-label={`Stop watching ${target.name}`} onClick={() => setStopping(true)}>
            Stop watching
          </Button>
        </div>
      </div>
      {open && (
        <div className="rounded-xl border bg-background px-3">
          <Matches target={target} />
        </div>
      )}
      <ConfirmDialog
        open={stopping}
        onOpenChange={setStopping}
        title={`Stop watching ${target.name}?`}
        description="Sonara stops checking it. What it found stays in your history, and nothing you added or downloaded is removed."
        confirmLabel="Stop watching"
        onConfirm={() => archive.mutateAsync()}
      />
    </li>
  );
}

/** The person's current (active and paused) targets of one kind, newest first. */
export function TargetList({ kind, empty, kindLabel }: { kind: TargetKind; empty: { icon: LucideIcon; title: string; description: string }; kindLabel?: (t: TargetView) => string | undefined }) {
  const list = useInfiniteQuery({
    queryKey: sourcesKeys.list({ kind }),
    queryFn: ({ pageParam }) => sourcesApi.list({ kind, limit: 50, cursor: pageParam }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
  });
  const items = list.data?.pages.flatMap((p) => p.items) ?? [];
  if (list.isPending) return <ListSkeleton rows={3} />;
  if (list.isError) return <ErrorState error={list.error} title="Couldn’t load what you watch" onRetry={() => void list.refetch()} />;
  if (items.length === 0) return <EmptyState icon={empty.icon} title={empty.title} description={empty.description} />;
  return (
    <div className="grid gap-3">
      <ul className="divide-y rounded-2xl border bg-card" aria-label="Watched" data-testid={`watch-targets-${kind}`}>
        {items.map((t) => (
          <TargetRow key={t.id} target={t} kindLabel={kindLabel?.(t)} />
        ))}
      </ul>
      {list.hasNextPage && (
        <Button variant="outline" className="justify-self-center" onClick={() => void list.fetchNextPage()} disabled={list.isFetchingNextPage}>
          {list.isFetchingNextPage ? "Loading…" : "Show more"}
        </Button>
      )}
    </div>
  );
}
