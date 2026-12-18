"use client";

import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, ArrowLeft, ExternalLink, History, ListChecks, ListMusic, Loader2, Play, RefreshCw, Rss, Trash2 } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { FormAlert } from "@/components/auth/form-alert";
import { SettingsSection } from "@/components/settings/settings-section";
import { RequirePermission } from "@/components/settings/settings-nav";
import { useMatchThresholds } from "@/components/imports/use-match-thresholds";
import { ChooseMatchDialog } from "@/components/subscriptions/choose-match-dialog";
import { SubscriptionFields, formStateFrom, settingsBody, type SubscriptionFormState } from "@/components/subscriptions/subscription-fields";
import { sourceDescription, useSubscriptionActions } from "@/components/subscriptions/subscriptions-panel";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { Skeleton } from "@/components/ui/skeleton";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { subscriptionsApi, tracksApi } from "@/lib/api/endpoints";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { Subscription, SubscriptionEntry, SubscriptionEntryStatus, SyncRun } from "@/lib/api/types";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { playTracks } from "@/lib/library/play";
import { invalidatePlaylist } from "@/lib/library/use-playlists";
import {
  ACQUISITION_INFO,
  MODE_INFO,
  SUB_ENTRY_STATUS,
  SYNC_STATE_LABELS,
  TRIGGER_LABELS,
  isSyncActive,
  scheduleLabel,
  syncPollInterval,
  syncRunSummary,
  validateSubscriptionForm,
} from "@/lib/subscriptions/format";
import { formatDateTime, formatDuration, formatRelativeTime } from "@/lib/utils/format";
import { cn } from "@/lib/utils";
import { RecycleBinNote } from "@/components/vault/recovery/bin-note";

const TONE_CLASS = {
  good: "border-success/40 text-success",
  warn: "border-warning/50 text-warning",
  bad: "border-destructive/40 text-destructive",
  active: "border-brand/40 text-brand-text",
  neutral: "border-border text-muted-foreground",
} as const;

function StatusChip({ status }: { status: SubscriptionEntryStatus }) {
  const info = SUB_ENTRY_STATUS[status] ?? { label: status, tone: "neutral" as const };
  return <span className={cn("inline-flex shrink-0 items-center rounded-full border px-2 py-0.5 text-xs font-medium", TONE_CLASS[info.tone])}>{info.label}</span>;
}

function RunRow({ run }: { run: SyncRun }) {
  const active = isSyncActive(run);
  const failed = run.state === "failed";
  return (
    <li className="grid min-w-0 gap-1 p-3" data-testid="sync-run" data-state={run.state}>
      <div className="flex min-w-0 flex-wrap items-center gap-2">
        {active && <Loader2 className="size-4 animate-spin text-brand" aria-hidden />}
        <span className={cn("text-sm font-medium", failed && "text-destructive")}>{SYNC_STATE_LABELS[run.state] ?? run.state}</span>
        <span className="text-xs text-muted-foreground">
          {TRIGGER_LABELS[run.trigger] ?? run.trigger} · <span title={formatDateTime(run.created_at)}>{formatRelativeTime(run.started_at ?? run.created_at)}</span>
        </span>
      </div>
      {!(failed && run.error && syncRunSummary(run) === "—") && <p className="text-xs tabular-nums text-muted-foreground">{syncRunSummary(run)}</p>}
      {run.error && <p className="break-words text-xs text-destructive">{run.error}</p>}
    </li>
  );
}

function EntryRow({ entry, onChooseMatch }: { entry: SubscriptionEntry; onChooseMatch?: () => void }) {
  const play = async () => {
    if (!entry.track_id) return;
    try {
      const track = await tracksApi.get(entry.track_id);
      playTracks([track], 0, { context: { type: "library", id: null }, source: { kind: "library" } });
    } catch (error) {
      toast.error(errorMessage(error, "That track isn’t available."));
    }
  };
  return (
    <li className="grid min-w-0 gap-2 p-3 sm:grid-cols-[2rem_minmax(0,1fr)_auto] sm:items-center" data-testid="subscription-entry">
      <span className="hidden text-right font-mono text-xs tabular-nums text-muted-foreground sm:block">{entry.position + 1}</span>
      <div className="min-w-0">
        <p className={cn("flex min-w-0 items-center gap-1.5 text-sm font-medium", entry.status === "removed" && "line-through decoration-muted-foreground/60")}>
          <span className="truncate">{entry.title}</span>
          {entry.source_url && (
            <a href={entry.source_url} target="_blank" rel="noopener noreferrer" className="shrink-0 rounded-sm text-muted-foreground outline-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring" aria-label={`Open ${entry.title} at the source`}>
              <ExternalLink className="size-3.5" aria-hidden />
            </a>
          )}
        </p>
        <p className="truncate text-xs text-muted-foreground">
          {[entry.artists.join(", ") || "Unknown artist", entry.duration_ms ? formatDuration(entry.duration_ms / 1000) : null].filter(Boolean).join(" · ")}
        </p>
        {entry.message && <p className="mt-0.5 break-words text-xs text-muted-foreground">{entry.message}</p>}
      </div>
      <div className="flex flex-wrap items-center gap-2 sm:justify-end">
        <StatusChip status={entry.status} />
        {entry.status === "matched" && entry.track_id && (
          <Button size="sm" variant="outline" onClick={() => void play()} aria-label={`Play ${entry.title}`}>
            <Play aria-hidden /> Play
          </Button>
        )}
        {onChooseMatch && (
          <Button size="sm" variant="outline" onClick={onChooseMatch} aria-label={`Choose a match for ${entry.title}`}>
            <ListChecks aria-hidden /> Choose a match
          </Button>
        )}
        {(entry.status === "acquiring" || entry.status === "awaiting_approval" || (entry.status === "failed" && entry.download_job_id)) && (
          <Button asChild size="sm" variant="ghost">
            <Link href="/downloads">View in Downloads</Link>
          </Button>
        )}
      </div>
    </li>
  );
}

function SettingsEditor({ sub }: { sub: Subscription }) {
  const queryClient = useQueryClient();
  const user = useCurrentUser();
  const canAcquire = hasPermission(user, "acquisition.request");
  const [state, setState] = useState<SubscriptionFormState>(() => formStateFrom(sub));
  const [errors, setErrors] = useState<Record<string, string>>({});
  // The missing-tracks mode is sent only when it changed (see settingsBody).
  const original = JSON.stringify(settingsBody(formStateFrom(sub), canAcquire, sub.acquisition_mode));
  const dirty = JSON.stringify(settingsBody(state, canAcquire, sub.acquisition_mode)) !== original;
  const save = useMutation({
    mutationFn: () => subscriptionsApi.update(sub.id, { ...settingsBody(state, canAcquire, sub.acquisition_mode), name: state.name.trim() || sub.name }),
    onSuccess: (updated) => {
      queryClient.setQueryData(queryKeys.subscription(sub.id), updated);
      void queryClient.invalidateQueries({ queryKey: queryKeys.subscriptions });
      setErrors({});
      toast.success("Subscription updated");
    },
    onError: (error) => {
      if (isApiError(error) && Object.keys(error.fields).length) setErrors(error.fieldErrors);
      else setErrors({ form: errorMessage(error, "Couldn’t save the subscription.") });
    },
  });
  return (
    <form
      noValidate
      onSubmit={(e) => {
        e.preventDefault();
        const next = validateSubscriptionForm(state, { requireUrl: false });
        if (!state.name.trim()) next.name = "Give the subscription a name.";
        setErrors(next);
        if (Object.keys(next).length === 0) save.mutate();
      }}
    >
      <SettingsSection
        id="subscription-settings"
        title="Settings"
        description="Changes apply from the next sync."
        footer={
          <>
            {dirty && (
              <Button type="button" variant="ghost" onClick={() => { setState(formStateFrom(sub)); setErrors({}); }}>
                Discard changes
              </Button>
            )}
            <Button type="submit" disabled={!dirty || save.isPending}>
              {save.isPending ? "Saving…" : "Save changes"}
            </Button>
          </>
        }
      >
        <FormAlert>{errors.form}</FormAlert>
        <SubscriptionFields
          state={state}
          onChange={(patch) => setState((s) => ({ ...s, ...patch }))}
          errors={errors}
          mode="edit"
          canAcquire={canAcquire}
          canAuthorize={false}
        />
      </SettingsSection>
    </form>
  );
}

function DeleteDialog({ sub, open, onOpenChange }: { sub: Subscription; open: boolean; onOpenChange: (open: boolean) => void }) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const [keep, setKeep] = useState("keep");
  const remove = useMutation({
    mutationFn: () => subscriptionsApi.remove(sub.id, keep === "keep"),
    onSuccess: () => {
      queryClient.removeQueries({ queryKey: ["subscriptions", "detail", sub.id] });
      void queryClient.invalidateQueries({ queryKey: queryKeys.subscriptions });
      invalidatePlaylist(queryClient, sub.playlist_id ?? undefined);
      toast.success(keep === "keep" ? "Unsubscribed. The playlist is now an ordinary playlist." : "Unsubscribed and deleted the playlist.");
      onOpenChange(false);
      router.push("/imports?tab=subscriptions");
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t delete the subscription.")),
  });
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-md">
        <DialogHeader>
          <DialogTitle>Unsubscribe from “{sub.name}”?</DialogTitle>
          <DialogDescription>
            Sonara stops checking the source. Audio already in your library is never deleted.
            <RecycleBinNote />
          </DialogDescription>
        </DialogHeader>
        <RadioGroup value={keep} onValueChange={setKeep} className="grid gap-2" aria-label="What happens to the playlist">
          {[
            ["keep", "Keep the playlist", "It becomes an ordinary playlist you can edit."],
            ["delete", "Delete the playlist", "The mirrored playlist is removed."],
          ].map(([value, title, description]) => (
            <Label key={value} htmlFor={`keep-${value}`} className="flex cursor-pointer items-start gap-3 rounded-xl border p-3 font-normal has-[[data-state=checked]]:border-brand has-[[data-state=checked]]:bg-brand/5">
              <RadioGroupItem id={`keep-${value}`} value={value} className="mt-0.5" />
              <span className="grid gap-0.5">
                <span className="text-sm font-medium">{title}</span>
                <span className="text-xs text-muted-foreground">{description}</span>
              </span>
            </Label>
          ))}
        </RadioGroup>
        <DialogFooter>
          <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button variant="destructive" onClick={() => remove.mutate()} disabled={remove.isPending}>
            {remove.isPending ? "Unsubscribing…" : "Unsubscribe"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function SubscriptionDetail() {
  const { id } = useParams<{ id: string }>();
  const queryClient = useQueryClient();
  const { setEnabled, syncNow } = useSubscriptionActions();
  const [filter, setFilter] = useState<"all" | SubscriptionEntryStatus>("all");
  const [deleting, setDeleting] = useState(false);
  const [syncing, setSyncing] = useState(false);
  const [choosing, setChoosing] = useState<SubscriptionEntry | null>(null);
  const user = useCurrentUser();
  const canAcquire = hasPermission(user, "acquisition.request");
  const thresholds = useMatchThresholds();

  const detail = useQuery({ queryKey: queryKeys.subscription(id), queryFn: () => subscriptionsApi.get(id) });
  const history = useQuery({
    queryKey: queryKeys.subscriptionHistory(id),
    queryFn: () => subscriptionsApi.history(id),
    enabled: detail.isSuccess,
    // Poll while a run is active, and briefly before the first run is recorded.
    refetchInterval: (q) => syncPollInterval(q.state.data?.items) || (q.state.data && q.state.data.items.length === 0 ? 2500 : false),
  });
  const entries = useQuery({
    queryKey: queryKeys.subscriptionEntries(id, filter),
    queryFn: () => subscriptionsApi.entries(id, filter === "all" ? null : filter),
    enabled: detail.isSuccess,
  });

  // A sync finished: refresh the subscription, its entries and the playlist.
  const active = useRef<Set<string>>(new Set());
  const runs = history.data?.items;
  useEffect(() => {
    if (!runs) return;
    const nowActive = new Set(runs.filter(isSyncActive).map((r) => r.id));
    const finished = [...active.current].some((rid) => !nowActive.has(rid));
    active.current = nowActive;
    if (finished) {
      void queryClient.invalidateQueries({ queryKey: queryKeys.subscription(id) });
      void queryClient.invalidateQueries({ queryKey: queryKeys.subscriptionEntriesAll(id) });
      void queryClient.invalidateQueries({ queryKey: queryKeys.subscriptions });
      const playlistId = queryClient.getQueryData<Subscription>(queryKeys.subscription(id))?.playlist_id;
      if (playlistId) invalidatePlaylist(queryClient, playlistId);
    }
  }, [runs, id, queryClient]);

  if (detail.isPending) {
    return (
      <div className="grid gap-4 pt-6" aria-hidden>
        <Skeleton className="h-10 w-1/2" />
        <Skeleton className="h-28" />
        <ListSkeleton rows={4} />
      </div>
    );
  }
  if (detail.isError) {
    const missing = isApiError(detail.error) && detail.error.status === 404;
    return (
      <div className="pt-8">
        <ErrorState error={detail.error} title={missing ? "This subscription doesn’t exist" : "Couldn’t load this subscription"} onRetry={missing ? undefined : () => void detail.refetch()} />
      </div>
    );
  }

  const sub = detail.data;
  const latest = runs?.[0];
  const running = Boolean(latest && isSyncActive(latest));
  const countEntries = Object.entries(sub.counts).filter(([, n]) => (n ?? 0) > 0) as [SubscriptionEntryStatus, number][];
  const total = countEntries.reduce((sum, [, n]) => sum + n, 0);

  return (
    <div className="grid min-w-0 gap-6 pt-4">
      <Link href="/imports?tab=subscriptions" className="inline-flex w-fit items-center gap-1 rounded-sm text-sm text-muted-foreground outline-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring">
        <ArrowLeft className="size-4" aria-hidden /> Subscriptions
      </Link>
      <header className="flex flex-wrap items-end justify-between gap-4">
        <div className="grid min-w-0 gap-1.5">
          <p className="flex items-center gap-1.5 text-xs font-semibold uppercase tracking-[0.1em] text-muted-foreground">
            <Rss className="size-3.5" aria-hidden /> Subscription
          </p>
          <h1 className="break-words text-2xl font-semibold tracking-[-0.02em] md:text-3xl" data-testid="subscription-title">
            {sub.name}
          </h1>
          <p className="flex min-w-0 flex-wrap items-center gap-x-1.5 text-sm text-muted-foreground">
            <a href={sub.source_url} target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-1 rounded-sm outline-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring">
              {sourceDescription(sub)} <ExternalLink className="size-3.5" aria-hidden />
            </a>
            <span>· {MODE_INFO[sub.mode]?.label ?? sub.mode}</span>
            <span data-testid="subscription-schedule">· {scheduleLabel(sub.schedule, sub.cron)}</span>
            <span>· {ACQUISITION_INFO[sub.acquisition_mode]?.label ?? sub.acquisition_mode}</span>
          </p>
          <p className="text-xs text-muted-foreground">
            {sub.last_sync_at ? `Last checked ${formatRelativeTime(sub.last_sync_at)}` : "Not checked yet"}
            {sub.last_success_at && sub.last_success_at !== sub.last_sync_at && ` · last successful ${formatRelativeTime(sub.last_success_at)}`}
            {sub.enabled && sub.next_sync_at && sub.schedule !== "manual" && ` · next check ${formatRelativeTime(sub.next_sync_at)}`}
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <div className="flex items-center gap-2 rounded-lg border px-3 py-1.5">
            <Switch id="sub-enabled" checked={sub.enabled} onCheckedChange={(v) => void setEnabled(sub, v)} />
            <Label htmlFor="sub-enabled" className="text-sm font-normal">
              {sub.enabled ? "Checking on schedule" : "Paused"}
            </Label>
          </div>
          <Button
            variant="outline"
            disabled={syncing || running}
            onClick={async () => {
              setSyncing(true);
              await syncNow(sub);
              setSyncing(false);
            }}
          >
            <RefreshCw className={running ? "animate-spin" : undefined} aria-hidden /> {running ? "Syncing…" : "Sync now"}
          </Button>
          <Button variant="ghost" onClick={() => setDeleting(true)}>
            <Trash2 aria-hidden /> Unsubscribe
          </Button>
        </div>
      </header>

      {sub.last_error && !running && (
        <div role="alert" className="flex items-start gap-2.5 rounded-xl border border-destructive/30 bg-destructive/5 p-3 text-sm" data-testid="subscription-error">
          <AlertTriangle className="mt-0.5 size-4 shrink-0 text-destructive" aria-hidden />
          <div className="grid min-w-0 gap-0.5">
            <p className="font-medium">The last sync failed</p>
            <p className="break-words text-muted-foreground">{sub.last_error}</p>
          </div>
        </div>
      )}

      {sub.playlist_id && (
        <section aria-label="Playlist" className="flex flex-wrap items-center gap-3 rounded-2xl border bg-card p-4">
          <span className="grid size-10 place-items-center rounded-lg bg-muted text-muted-foreground" aria-hidden>
            <ListMusic className="size-5" />
          </span>
          <p className="min-w-0 flex-1 text-sm text-muted-foreground">
            <span className="font-medium text-foreground">Mirrored playlist.</span> It follows the source’s tracks and order, so it can’t be edited
            directly; change what’s included with the settings below.
          </p>
          <Button asChild variant="outline">
            <Link href={`/playlists/${sub.playlist_id}`} data-testid="subscription-playlist">
              Open playlist
            </Link>
          </Button>
        </section>
      )}

      <section aria-label="Sync history" className="grid min-w-0 gap-3">
        <h2 className="text-lg font-semibold tracking-tight">Sync history</h2>
        {history.isPending ? (
          <ListSkeleton rows={2} />
        ) : history.isError ? (
          <ErrorState error={history.error} title="Couldn’t load the sync history" onRetry={() => void history.refetch()} />
        ) : history.data.items.length === 0 ? (
          <EmptyState icon={History} title="No syncs yet" description="The first sync starts right after subscribing." />
        ) : (
          <ul className="divide-y rounded-2xl border bg-card" aria-label="Sync runs">
            {history.data.items.slice(0, 20).map((run) => (
              <RunRow key={run.id} run={run} />
            ))}
          </ul>
        )}
      </section>

      <section aria-label="Items" className="grid min-w-0 gap-3">
        <h2 className="text-lg font-semibold tracking-tight">Items from the source</h2>
        {total > 0 && (
          <Tabs value={filter} onValueChange={(v) => setFilter(v as typeof filter)} className="min-w-0">
            <TabsList className="scrollbar-thin h-9 w-full justify-start overflow-x-auto overflow-y-hidden sm:w-fit">
              <TabsTrigger value="all" className="flex-none">
                All <span className="ml-1 tabular-nums text-muted-foreground">{total}</span>
              </TabsTrigger>
              {countEntries.map(([status, n]) => (
                <TabsTrigger key={status} value={status} className="flex-none">
                  {SUB_ENTRY_STATUS[status]?.label ?? status} <span className="ml-1 tabular-nums text-muted-foreground">{n}</span>
                </TabsTrigger>
              ))}
            </TabsList>
          </Tabs>
        )}
        {entries.isPending ? (
          <ListSkeleton rows={3} />
        ) : entries.isError ? (
          <ErrorState error={entries.error} title="Couldn’t load the items" onRetry={() => void entries.refetch()} />
        ) : entries.data.items.length === 0 ? (
          <EmptyState icon={ListMusic} title={filter === "all" ? "No items yet" : "Nothing with this status"} description={filter === "all" ? "Items appear after a successful sync." : undefined} />
        ) : (
          <ul className="divide-y rounded-2xl border bg-card" aria-label="Source items">
            {entries.data.items.map((entry) => (
              <EntryRow
                key={entry.id}
                entry={entry}
                onChooseMatch={canAcquire && entry.status === "unmatched" && entry.found_candidates?.length ? () => setChoosing(entry) : undefined}
              />
            ))}
          </ul>
        )}
      </section>

      <SettingsEditor key={JSON.stringify([sub.schedule, sub.cron, sub.mode, sub.acquisition_mode, sub.removal_policy, sub.name, sub.min_duration_s, sub.max_duration_s, sub.max_entries])} sub={sub} />
      <DeleteDialog sub={sub} open={deleting} onOpenChange={setDeleting} />
      {choosing && (
        <ChooseMatchDialog
          key={choosing.id}
          subscriptionId={sub.id}
          entry={choosing}
          sourceLabel={sub.provider === "spotify" ? "Spotify" : "source"}
          thresholds={thresholds}
          open
          onOpenChange={(open) => !open && setChoosing(null)}
        />
      )}
    </div>
  );
}

export default function SubscriptionPage() {
  return (
    <RequirePermission permission="imports.create">
      <SubscriptionDetail />
    </RequirePermission>
  );
}
