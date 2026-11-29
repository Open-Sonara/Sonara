"use client";

import Link from "next/link";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, ExternalLink, Plus, RefreshCw, Rss } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { DemoAware } from "@/components/demo/demo-reason";
import { Button } from "@/components/ui/button";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { subscriptionsApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { Subscription } from "@/lib/api/types";
import { subscriptionSourceLabel } from "@/lib/acquisition/sources";
import { countsSummary, scheduleLabel } from "@/lib/subscriptions/format";
import { formatRelativeTime } from "@/lib/utils/format";
import { NewSubscriptionDialog } from "./new-subscription-dialog";

/** "YouTube playlist", "Spotify playlist", "Feed". */
export function sourceDescription(sub: Pick<Subscription, "provider" | "source_kind">): string {
  return subscriptionSourceLabel(sub);
}

/** Shared toggle + Sync now handlers for a subscription. */
export function useSubscriptionActions() {
  const queryClient = useQueryClient();
  const refresh = (id: string) => {
    void queryClient.invalidateQueries({ queryKey: queryKeys.subscriptions });
    void queryClient.invalidateQueries({ queryKey: queryKeys.subscription(id) });
    void queryClient.invalidateQueries({ queryKey: queryKeys.subscriptionHistory(id) });
  };
  return {
    setEnabled: async (sub: Subscription, enabled: boolean) => {
      try {
        await subscriptionsApi.update(sub.id, { enabled });
        toast.success(enabled ? `“${sub.name}” is checked on its schedule again` : `Paused “${sub.name}”`);
      } catch (error) {
        toast.error(errorMessage(error, "Couldn’t change the subscription."));
      } finally {
        refresh(sub.id);
      }
    },
    syncNow: async (sub: Subscription) => {
      try {
        await subscriptionsApi.sync(sub.id);
        toast.success(`Syncing “${sub.name}”`);
      } catch (error) {
        toast.error(errorMessage(error, "Couldn’t start the sync."));
      } finally {
        refresh(sub.id);
      }
    },
  };
}

function SubscriptionRow({ sub, onSynced }: { sub: Subscription; onSynced: () => void }) {
  const { setEnabled, syncNow } = useSubscriptionActions();
  const [busy, setBusy] = useState(false);
  const summary = countsSummary(sub.counts);
  return (
    <li className="grid min-w-0 gap-2 p-4 sm:grid-cols-[minmax(0,1fr)_auto] sm:items-start" data-testid="subscription-row">
      <div className="grid min-w-0 gap-1">
        <div className="flex min-w-0 flex-wrap items-center gap-2">
          <Link href={`/subscriptions/${sub.id}`} className="min-w-0 truncate rounded-sm font-medium outline-none hover:underline focus-visible:ring-2 focus-visible:ring-ring">
            {sub.name}
          </Link>
          {!sub.enabled && <span className="rounded-full border px-2 py-0.5 text-xs text-muted-foreground">Paused</span>}
        </div>
        <p className="flex min-w-0 flex-wrap items-center gap-x-1.5 text-xs text-muted-foreground">
          <a href={sub.source_url} target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-1 rounded-sm outline-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring">
            {sourceDescription(sub)} <ExternalLink className="size-3" aria-hidden />
          </a>
          <span>· {scheduleLabel(sub.schedule, sub.cron)}</span>
          <span>· {sub.last_sync_at ? `checked ${formatRelativeTime(sub.last_sync_at)}` : "not checked yet"}</span>
          {sub.enabled && sub.next_sync_at && sub.schedule !== "manual" && <span>· next {formatRelativeTime(sub.next_sync_at)}</span>}
        </p>
        {summary && <p className="text-xs tabular-nums text-muted-foreground">{summary}</p>}
        {sub.last_error && (
          <p className="flex min-w-0 items-start gap-1.5 text-xs text-destructive" data-testid="subscription-error">
            <AlertTriangle className="mt-0.5 size-3.5 shrink-0" aria-hidden />
            <span className="line-clamp-2 break-words">Last sync failed: {sub.last_error}</span>
          </p>
        )}
      </div>
      <div className="flex items-center gap-3">
        <div className="flex items-center gap-2">
          <Switch id={`sub-enabled-${sub.id}`} checked={sub.enabled} onCheckedChange={(v) => void setEnabled(sub, v)} aria-label={`Check “${sub.name}” on its schedule`} />
          <label htmlFor={`sub-enabled-${sub.id}`} className="text-xs text-muted-foreground">
            {sub.enabled ? "On" : "Paused"}
          </label>
        </div>
        <Button
          size="sm"
          variant="outline"
          disabled={busy}
          onClick={async () => {
            setBusy(true);
            await syncNow(sub);
            onSynced();
            setBusy(false);
          }}
          aria-label={`Sync ${sub.name} now`}
        >
          <RefreshCw className={busy ? "animate-spin" : undefined} aria-hidden /> Sync now
        </Button>
      </div>
    </li>
  );
}

export function SubscriptionsPanel() {
  const [creating, setCreating] = useState(false);
  const [fastUntil, setFastUntil] = useState(0);
  const list = useQuery({
    queryKey: queryKeys.subscriptions,
    queryFn: subscriptionsApi.list,
    // Quick refresh right after creating or syncing (first sync results), slow otherwise.
    refetchInterval: (q) => (Date.now() < fastUntil || q.state.data?.items.some((s) => s.enabled && !s.last_sync_at) ? 2500 : 60_000),
  });
  const speedUp = () => setFastUntil(Date.now() + 30_000);
  const items = list.data ? [...list.data.items].sort((a, b) => a.name.localeCompare(b.name)) : [];
  const queryClient = useQueryClient();
  const [syncingAll, setSyncingAll] = useState(false);
  const syncAll = async () => {
    setSyncingAll(true);
    try {
      const { queued, running } = await subscriptionsApi.syncAll();
      toast.success(
        queued || running
          ? `Checking ${queued.toLocaleString()} subscription${queued === 1 ? "" : "s"} now${running ? ` (${running.toLocaleString()} already being checked)` : ""}.`
          : "Nothing to check: every subscription is turned off or a one-time snapshot.",
      );
      speedUp();
      void queryClient.invalidateQueries({ queryKey: queryKeys.subscriptions });
    } catch (error) {
      toast.error(errorMessage(error, "Couldn’t start the checks."));
    } finally {
      setSyncingAll(false);
    }
  };

  return (
    <div className="grid min-w-0 gap-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <p className="max-w-2xl text-sm text-muted-foreground">
          A subscription follows a YouTube playlist or channel, a Spotify playlist, a Jamendo, Internet Archive or SoundCloud playlist or artist, or an
          RSS or podcast feed. Sonara checks it on your schedule and keeps a Sonara playlist in step with it, downloading new tracks if you allow it.
        </p>
        <DemoAware feature="outbound">
          {(demo) => (
            <div className="flex flex-wrap gap-2">
              {items.length > 0 && (
                <Button variant="outline" onClick={() => void syncAll()} disabled={demo.disabled || syncingAll} aria-describedby={demo["aria-describedby"]}>
                  <RefreshCw className={syncingAll ? "animate-spin" : undefined} aria-hidden /> {syncingAll ? "Starting…" : "Sync all now"}
                </Button>
              )}
              <Button
                onClick={() => {
                  setCreating(true);
                }}
                disabled={demo.disabled}
                aria-describedby={demo["aria-describedby"]}
              >
                <Plus aria-hidden /> New subscription
              </Button>
            </div>
          )}
        </DemoAware>
      </div>
      {list.isPending ? (
        <ListSkeleton rows={2} />
      ) : list.isError ? (
        <ErrorState error={list.error} title="Couldn’t load subscriptions" onRetry={() => void list.refetch()} />
      ) : items.length === 0 ? (
        <EmptyState
          icon={Rss}
          title="No subscriptions yet"
          description="Subscribe to a playlist you follow and new tracks show up in Sonara on their own."
          action={
            <DemoAware feature="outbound" className="justify-center">
              {(demo) => (
                <Button onClick={() => setCreating(true)} disabled={demo.disabled} aria-describedby={demo["aria-describedby"]}>
                  <Plus aria-hidden /> New subscription
                </Button>
              )}
            </DemoAware>
          }
        />
      ) : (
        <ul className="divide-y rounded-2xl border bg-card" aria-label="Subscriptions">
          {items.map((sub) => (
            <SubscriptionRow key={sub.id} sub={sub} onSynced={speedUp} />
          ))}
        </ul>
      )}
      <NewSubscriptionDialog
        open={creating}
        onOpenChange={(open) => {
          setCreating(open);
          if (!open) speedUp();
        }}
      />
    </div>
  );
}
