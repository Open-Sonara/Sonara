"use client";

import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Database, Download, Pencil, Pin, PinOff, Plus, Search, Trash2 } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { EntityPicker } from "@/components/flow/run-dialog";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { NumberInput, SelectField } from "@/components/ui/fields";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage } from "@/lib/api/errors";
import { storageApi, storageKeys } from "@/lib/storage/api";
import {
  CACHE_POLICY_DEFAULTS,
  CACHE_POLICY_DESCRIPTIONS,
  CACHE_POLICY_LABELS,
  CACHE_POLICY_PARAMS,
  cacheReasonLabel,
  cachedFileName,
  describeCachePolicy,
  formatCount,
  formatPercent,
  policyNeedsTarget,
} from "@/lib/storage/location-display";
import { validateCacheSettings } from "@/lib/storage/location-form";
import type { CacheEntry, CachePolicy, CachePolicyIn, CachePolicyKind } from "@/lib/storage/types";
import { formatBytes, formatRelativeTime } from "@/lib/utils/format";
import { useDebouncedValue } from "@/lib/utils/use-debounced-value";
import { hasErrors, type FieldErrors } from "@/lib/utils/validation";
import { PageIntro, SettingsSection } from "../settings-section";
import { useSettingsGroup } from "../use-settings-group";
import { ChoiceCards } from "./location-fields";
import { Fact, Segmented, StorageNotice, UsageBar } from "./storage-parts";

function useRefreshCache() {
  const queryClient = useQueryClient();
  return () => void queryClient.invalidateQueries({ queryKey: storageKeys.cache });
}

function Summary() {
  const refresh = useRefreshCache();
  const summary = useQuery({ queryKey: storageKeys.cache, queryFn: storageApi.cache, refetchInterval: (q) => (q.state.data && q.state.data.downloading > 0 ? 5_000 : false) });
  const [evicting, setEvicting] = useState(false);
  const prefetch = useMutation({
    mutationFn: storageApi.prefetch,
    onSuccess: (r) => {
      toast.success(r.queued > 0 ? `Queued ${formatCount(r.queued)} recording${r.queued === 1 ? "" : "s"} to download.` : "Nothing to prefetch: the policies’ music is already cached.");
      refresh();
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t start prefetching.")),
  });
  const s = summary.data;
  return (
    <SettingsSection
      id="cache-summary"
      title="This server’s cache"
      footer={
        s && (
          <>
            <Button variant="outline" onClick={() => setEvicting(true)} disabled={s.entries === s.pinned}>
              <Trash2 aria-hidden /> Evict everything not pinned
            </Button>
            <Button variant="outline" onClick={() => prefetch.mutate()} disabled={prefetch.isPending || !s.enabled}>
              <Download aria-hidden /> {prefetch.isPending ? "Starting…" : "Prefetch now"}
            </Button>
          </>
        )
      }
    >
      {summary.isPending ? (
        <Skeleton className="h-28" />
      ) : summary.isError ? (
        <ErrorState error={summary.error} title="Couldn’t load the cache" onRetry={() => void summary.refetch()} />
      ) : (
        s && (
          <div className="grid gap-4" data-testid="cache-summary">
            {!s.enabled && <StorageNotice tone="warning">The cache is off. Remote music streams from its provider every time, and nothing plays while a provider is down.</StorageNotice>}
            <UsageBar used={s.used_bytes} quota={s.max_bytes} className="max-w-md" />
            <dl className="grid grid-cols-2 gap-3 sm:grid-cols-5">
              <Fact label="Free disk space">{s.free_bytes != null ? formatBytes(s.free_bytes) : "—"}</Fact>
              <Fact label="Files">{formatCount(s.entries)}</Fact>
              <Fact label="Pinned">{formatCount(s.pinned)}</Fact>
              <Fact label="Downloading">{formatCount(s.downloading)}</Fact>
              <Fact label="Hit ratio, 7 days">{formatPercent(s.hit_ratio_7d)}</Fact>
            </dl>
          </div>
        )
      )}
      <ConfirmDialog
        open={evicting}
        onOpenChange={setEvicting}
        title="Evict everything not pinned?"
        description="Every cached file that isn’t pinned is removed from this server. The music stays at its provider and is downloaded again when it’s played."
        confirmLabel="Evict"
        destructive
        onConfirm={async () => {
          try {
            const r = await storageApi.evict({ unpinned: true });
            toast.success(`Evicted ${formatCount(r.evicted)} file${r.evicted === 1 ? "" : "s"}, freeing ${formatBytes(r.freed_bytes)}.`);
            refresh();
          } catch (error) {
            toast.error(errorMessage(error, "Couldn’t evict the cache."));
            throw error;
          }
        }}
      />
    </SettingsSection>
  );
}

function CacheSettings() {
  const settings = useSettingsGroup("storage_cache", validateCacheSettings);
  const v = settings.value;
  const set = <K extends keyof NonNullable<typeof v>>(key: K, value: NonNullable<typeof v>[K]) => settings.setDraft((c) => ({ ...c, [key]: value }));
  return (
    <form
      noValidate
      onSubmit={(e) => {
        e.preventDefault();
        void settings.save();
      }}
    >
      <SettingsSection
        id="cache-settings"
        title="Cache settings"
        footer={
          v && (
            <Button type="submit" disabled={!settings.dirty || settings.saving}>
              {settings.saving ? "Saving…" : "Save changes"}
            </Button>
          )
        }
      >
        {settings.query.isPending ? (
          <Skeleton className="h-64" />
        ) : settings.query.isError ? (
          <ErrorState error={settings.query.error} title="Couldn’t load the cache settings" onRetry={() => void settings.query.refetch()} />
        ) : (
          v && (
            <div className="grid gap-5">
              <SwitchRow className="pt-0" title="Cache remote music" description="Keep copies of remote music on this server." control={(p) => <Switch {...p} checked={v.enabled} onCheckedChange={(on) => set("enabled", on)} />} />
              <div className="grid gap-4 sm:grid-cols-3">
                <FormField label="Largest size" error={settings.errors.max_size_gb}>
                  {(c) => <NumberInput {...c} value={v.max_size_gb} onValueChange={(n) => set("max_size_gb", n)} suffix="GB" />}
                </FormField>
                <FormField label="Keep this much disk free" error={settings.errors.min_free_gb} hint="The cache shrinks when free space drops below it.">
                  {(c) => <NumberInput {...c} value={v.min_free_gb} onValueChange={(n) => set("min_free_gb", n)} suffix="GB" />}
                </FormField>
                <FormField label="Remove files unused for" error={settings.errors.expiration_days} hint="0 keeps them until space is needed.">
                  {(c) => <NumberInput {...c} value={v.expiration_days} onValueChange={(n) => set("expiration_days", n)} suffix="days" />}
                </FormField>
              </div>
              <ChoiceCards
                label="When space runs out, remove first"
                showLabel
                value={v.eviction}
                onChange={(eviction) => set("eviction", eviction)}
                options={[
                  { value: "lru", title: "Least recently used", description: "Files that haven’t been played for the longest time." },
                  { value: "lfu", title: "Least frequently used", description: "Files played the fewest times." },
                ]}
              />
              <p className="text-xs text-muted-foreground">Pinned files are never removed to make space.</p>
              <div className="grid rounded-xl border px-4">
                <SwitchRow title="Cache what’s played" description="Keep a copy when remote music is played." control={(p) => <Switch {...p} checked={v.cache_on_play} onCheckedChange={(on) => set("cache_on_play", on)} />} />
                <SwitchRow className="border-t" title="Prefetch" description="Download what the cache policies ask for in the background." control={(p) => <Switch {...p} checked={v.prefetch} onCheckedChange={(on) => set("prefetch", on)} />} />
                <SwitchRow className="border-t" title="Clean up automatically" description="Remove expired files and shrink to the size limit regularly." control={(p) => <Switch {...p} checked={v.auto_cleanup} onCheckedChange={(on) => set("auto_cleanup", on)} />} />
              </div>
              <div className="grid gap-4 sm:grid-cols-3">
                <FormField label="Prefetch every" error={settings.errors.prefetch_interval_minutes}>
                  {(c) => <NumberInput {...c} value={v.prefetch_interval_minutes} onValueChange={(n) => set("prefetch_interval_minutes", n)} suffix="minutes" disabled={!v.prefetch} />}
                </FormField>
                <FormField label="Downloads at once" error={settings.errors.max_concurrent_downloads}>
                  {(c) => <NumberInput {...c} value={v.max_concurrent_downloads} onValueChange={(n) => set("max_concurrent_downloads", n)} />}
                </FormField>
                <FormField label="Largest file to cache" error={settings.errors.max_item_mb}>
                  {(c) => <NumberInput {...c} value={v.max_item_mb} onValueChange={(n) => set("max_item_mb", n)} suffix="MB" />}
                </FormField>
              </div>
              <p className="text-xs text-muted-foreground">Each storage location can also always or never be cached, in its settings.</p>
            </div>
          )
        )}
      </SettingsSection>
    </form>
  );
}

// --- policies -----------------------------------------------------------------------------------------------------

interface PolicyDraft {
  kind: CachePolicyKind;
  enabled: boolean;
  target: { id: string; title: string; detail: string | null } | null;
  min_plays: number;
  days: number;
  limit: number;
  locationId: string;
  priority: number;
}

const ANY_LOCATION = "__any";

function draftFromPolicy(p: CachePolicy | null): PolicyDraft {
  const num = (v: unknown, fallback: number) => (typeof v === "number" && Number.isFinite(v) ? v : fallback);
  return {
    kind: p?.kind ?? "frequent",
    enabled: p?.enabled ?? true,
    target: p?.target ? { id: p.target.id, title: p.target.name, detail: null } : null,
    min_plays: num(p?.params.min_plays, CACHE_POLICY_DEFAULTS.min_plays),
    days: num(p?.params.days, CACHE_POLICY_DEFAULTS.days),
    limit: num(p?.params.limit, CACHE_POLICY_DEFAULTS.limit),
    locationId: p?.location?.id ?? ANY_LOCATION,
    priority: p?.priority ?? 100,
  };
}

export function validatePolicyDraft(d: PolicyDraft): FieldErrors {
  const errors: FieldErrors = {};
  if (policyNeedsTarget(d.kind) && !d.target) errors.target = `Choose ${d.kind === "album" ? "an album" : `a ${d.kind}`}.`;
  for (const key of CACHE_POLICY_PARAMS[d.kind]) {
    if (!Number.isInteger(d[key]) || d[key] < 1) errors[key] = "Use a whole number of 1 or more.";
  }
  if (!Number.isInteger(d.priority) || d.priority < 0) errors.priority = "Use a whole number of 0 or more.";
  return errors;
}

export function policyBody(d: PolicyDraft): CachePolicyIn {
  return {
    kind: d.kind,
    enabled: d.enabled,
    target_id: policyNeedsTarget(d.kind) ? (d.target?.id ?? null) : null,
    params: Object.fromEntries(CACHE_POLICY_PARAMS[d.kind].map((k) => [k, d[k]])),
    location_id: d.locationId === ANY_LOCATION ? null : d.locationId,
    priority: d.priority,
  };
}

function PolicyDialog({ policy, open, onOpenChange }: { policy: CachePolicy | null; open: boolean; onOpenChange: (open: boolean) => void }) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-lg">{open && <PolicyForm policy={policy} onDone={() => onOpenChange(false)} />}</DialogContent>
    </Dialog>
  );
}

function PolicyForm({ policy, onDone }: { policy: CachePolicy | null; onDone: () => void }) {
  const queryClient = useQueryClient();
  const [draft, setDraft] = useState<PolicyDraft>(() => draftFromPolicy(policy));
  const [shown, setShown] = useState(false);
  const locations = useQuery({ queryKey: storageKeys.locations, queryFn: () => storageApi.locations() });
  const errors = validatePolicyDraft(draft);
  const set = <K extends keyof PolicyDraft>(key: K, value: PolicyDraft[K]) => setDraft((d) => ({ ...d, [key]: value }));
  const save = useMutation({
    mutationFn: () => (policy ? storageApi.updateCachePolicy(policy.id, policyBody(draft)) : storageApi.createCachePolicy(policyBody(draft))),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: storageKeys.cachePolicies });
      toast.success(policy ? "Policy saved." : "Policy added. The next prefetch follows it.");
      onDone();
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t save the policy.")),
  });
  const remote = (locations.data?.items ?? []).filter((l) => l.provider.kind !== "local");
  const err = shown ? errors : {};
  return (
    <form
      noValidate
      className="grid gap-4"
      onSubmit={(e) => {
        e.preventDefault();
        setShown(true);
        if (!hasErrors(errors)) save.mutate();
      }}
    >
      <DialogHeader>
        <DialogTitle>{policy ? "Edit cache policy" : "Add a cache policy"}</DialogTitle>
        <DialogDescription>Policies tell the cache what to download ahead of time, so it plays instantly and during outages.</DialogDescription>
      </DialogHeader>
      <FormField label="Keep on this server" hint={CACHE_POLICY_DESCRIPTIONS[draft.kind]}>
        {(c) => (
          <SelectField<CachePolicyKind>
            {...c}
            value={draft.kind}
            onValueChange={(kind) => setDraft((d) => ({ ...d, kind, target: d.kind === kind ? d.target : null }))}
            options={(Object.keys(CACHE_POLICY_LABELS) as CachePolicyKind[]).map((k) => ({ value: k, label: CACHE_POLICY_LABELS[k] }))}
          />
        )}
      </FormField>
      {policyNeedsTarget(draft.kind) && (
        <div className="grid gap-1.5" data-testid="policy-target">
          <p className="text-sm font-medium">{draft.kind === "playlist" ? "Playlist" : draft.kind === "artist" ? "Artist" : "Album"}</p>
          {draft.target && (
            <p className="text-sm">
              Chosen: <span className="font-medium">{draft.target.title}</span>
            </p>
          )}
          <EntityPicker type={draft.kind} value={draft.target} onChange={(choice) => set("target", choice)} />
          {err.target && (
            <p className="text-[0.8rem] text-destructive" role="alert">
              {err.target}
            </p>
          )}
        </div>
      )}
      {CACHE_POLICY_PARAMS[draft.kind].length > 0 && (
        <div className="grid gap-4 sm:grid-cols-3">
          {CACHE_POLICY_PARAMS[draft.kind].includes("min_plays") && (
            <FormField label="Played at least" error={err.min_plays}>
              {(c) => <NumberInput {...c} value={draft.min_plays} onValueChange={(v) => set("min_plays", v)} suffix="times" />}
            </FormField>
          )}
          {CACHE_POLICY_PARAMS[draft.kind].includes("days") && (
            <FormField label="In the last" error={err.days}>
              {(c) => <NumberInput {...c} value={draft.days} onValueChange={(v) => set("days", v)} suffix="days" />}
            </FormField>
          )}
          {CACHE_POLICY_PARAMS[draft.kind].includes("limit") && (
            <FormField label="At most" error={err.limit}>
              {(c) => <NumberInput {...c} value={draft.limit} onValueChange={(v) => set("limit", v)} suffix="songs" />}
            </FormField>
          )}
        </div>
      )}
      <div className="grid gap-4 sm:grid-cols-2">
        <FormField label="From" hint="Only remote locations are cached.">
          {(c) => (
            <SelectField
              {...c}
              value={draft.locationId}
              onValueChange={(v) => set("locationId", v)}
              options={[{ value: ANY_LOCATION, label: "Every remote location" }, ...remote.map((l) => ({ value: l.id, label: l.name }))]}
            />
          )}
        </FormField>
        <FormField label="Priority" error={err.priority} hint="Lower numbers download first.">
          {(c) => <NumberInput {...c} value={draft.priority} onValueChange={(v) => set("priority", v)} />}
        </FormField>
      </div>
      <div className="rounded-xl border px-4">
        <SwitchRow title="Enabled" control={(p) => <Switch {...p} checked={draft.enabled} onCheckedChange={(v) => set("enabled", v)} />} />
      </div>
      <DialogFooter>
        <Button type="button" variant="outline" onClick={onDone}>
          Cancel
        </Button>
        <Button type="submit" disabled={save.isPending}>
          {save.isPending ? "Saving…" : policy ? "Save policy" : "Add policy"}
        </Button>
      </DialogFooter>
    </form>
  );
}

function Policies() {
  const queryClient = useQueryClient();
  const policies = useQuery({ queryKey: storageKeys.cachePolicies, queryFn: storageApi.cachePolicies });
  const [editing, setEditing] = useState<CachePolicy | null>(null);
  const [adding, setAdding] = useState(false);
  const [removing, setRemoving] = useState<CachePolicy | null>(null);
  const toggle = useMutation({
    mutationFn: (p: CachePolicy) => storageApi.updateCachePolicy(p.id, { enabled: !p.enabled }),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: storageKeys.cachePolicies }),
    onError: (e) => toast.error(errorMessage(e, "Couldn’t change the policy.")),
  });
  const items = [...(policies.data?.items ?? [])].sort((a, b) => a.priority - b.priority);
  return (
    <SettingsSection
      id="cache-policies"
      title="Policies"
      description="What to download ahead of time. Manual pins (below, or from a track’s menu) always stay."
      footer={
        <Button variant="outline" onClick={() => setAdding(true)} data-testid="policy-add">
          <Plus aria-hidden /> Add a policy
        </Button>
      }
    >
      {policies.isPending ? (
        <ListSkeleton rows={2} />
      ) : policies.isError ? (
        <ErrorState error={policies.error} title="Couldn’t load the policies" onRetry={() => void policies.refetch()} />
      ) : items.length === 0 ? (
        <p className="text-sm text-muted-foreground">No policies. The cache keeps what’s played (when that’s on) and what’s pinned.</p>
      ) : (
        <ul className="grid gap-2" aria-label="Cache policies">
          {items.map((p) => (
            <li key={p.id} className="flex min-w-0 flex-wrap items-center gap-3 rounded-xl border bg-background/40 p-3" data-testid="cache-policy">
              <div className="grid min-w-0 flex-1 gap-0.5">
                <span className="text-sm font-medium">{CACHE_POLICY_LABELS[p.kind]}</span>
                <span className="text-xs break-words text-muted-foreground">{describeCachePolicy(p)}</span>
              </div>
              <Switch checked={p.enabled} onCheckedChange={() => toggle.mutate(p)} aria-label={`${CACHE_POLICY_LABELS[p.kind]} policy enabled`} />
              <Button size="icon-sm" variant="ghost" onClick={() => setEditing(p)} aria-label={`Edit the ${CACHE_POLICY_LABELS[p.kind].toLowerCase()} policy`}>
                <Pencil aria-hidden />
              </Button>
              <Button size="icon-sm" variant="ghost" className="text-destructive hover:text-destructive" onClick={() => setRemoving(p)} aria-label={`Delete the ${CACHE_POLICY_LABELS[p.kind].toLowerCase()} policy`}>
                <Trash2 aria-hidden />
              </Button>
            </li>
          ))}
        </ul>
      )}
      <PolicyDialog policy={null} open={adding} onOpenChange={setAdding} />
      <PolicyDialog policy={editing} open={editing !== null} onOpenChange={(o) => !o && setEditing(null)} />
      <ConfirmDialog
        open={removing !== null}
        onOpenChange={(o) => !o && setRemoving(null)}
        title="Delete this policy?"
        description="Files it cached stay until they expire or space is needed."
        confirmLabel="Delete policy"
        destructive
        onConfirm={async () => {
          if (!removing) return;
          try {
            await storageApi.deleteCachePolicy(removing.id);
            void queryClient.invalidateQueries({ queryKey: storageKeys.cachePolicies });
            toast.success("Policy deleted.");
          } catch (error) {
            toast.error(errorMessage(error, "Couldn’t delete the policy."));
            throw error;
          }
        }}
      />
    </SettingsSection>
  );
}

// --- entries ------------------------------------------------------------------------------------------------------

type PinFilter = "all" | "pinned" | "unpinned";

const STATE_LABELS: Record<CacheEntry["state"], string> = { ready: "Ready", downloading: "Downloading", failed: "Failed" };

const entryName = (e: CacheEntry): string => cachedFileName(e);

function Entries() {
  const queryClient = useQueryClient();
  const refresh = useRefreshCache();
  const [filter, setFilter] = useState<PinFilter>("all");
  const [query, setQuery] = useState("");
  const q = useDebouncedValue(query.trim(), 300);
  const pinned = filter === "all" ? undefined : filter === "pinned";
  const entries = useInfiniteQuery({
    queryKey: storageKeys.cacheEntries(pinned, q),
    queryFn: ({ pageParam }) => storageApi.cacheEntries({ pinned, q, cursor: pageParam, limit: 50 }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
  });
  const after = () => {
    refresh();
    void queryClient.invalidateQueries({ queryKey: ["storage", "cache", "entries"] });
  };
  const pin = useMutation({
    mutationFn: async ({ entry, on }: { entry: CacheEntry; on: boolean }) => {
      const trackIds = entry.track ? [entry.track.id] : [];
      if (on) await storageApi.pin({ track_ids: trackIds });
      else await storageApi.unpin({ track_ids: trackIds });
    },
    onSuccess: (_r, { entry, on }) => {
      toast.success(on ? `Pinned “${entryName(entry)}”. It stays in the cache.` : `Unpinned “${entryName(entry)}”.`);
      after();
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t change the pin.")),
  });
  const evict = useMutation({
    mutationFn: (entry: CacheEntry) => storageApi.evict({ entry_ids: [entry.id] }),
    onSuccess: (r, entry) => {
      toast.success(`Evicted “${entryName(entry)}”, freeing ${formatBytes(r.freed_bytes)}.`);
      after();
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t evict it.")),
  });
  const items = entries.data?.pages.flatMap((p) => p.items) ?? [];
  return (
    <SettingsSection id="cache-entries" title="Cached files">
      <div className="flex flex-wrap items-center gap-3">
        <Segmented<PinFilter>
          label="Show"
          value={filter}
          onChange={setFilter}
          options={[
            { value: "all", label: "All" },
            { value: "pinned", label: "Pinned" },
            { value: "unpinned", label: "Not pinned" },
          ]}
          testId="cache-filter"
        />
        <div className="relative min-w-0 flex-1 sm:max-w-xs">
          <Search className="pointer-events-none absolute top-1/2 left-2.5 size-4 -translate-y-1/2 text-muted-foreground" aria-hidden />
          <Input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Search cached music" aria-label="Search cached music" className="pl-8" type="search" />
        </div>
      </div>
      {entries.isPending ? (
        <ListSkeleton rows={4} />
      ) : entries.isError ? (
        <ErrorState error={entries.error} title="Couldn’t load the cached files" onRetry={() => void entries.refetch()} />
      ) : items.length === 0 ? (
        <EmptyState icon={Database} title={q || filter !== "all" ? "Nothing matches" : "The cache is empty"} description={q || filter !== "all" ? "Try another search or filter." : "Remote music shows up here once it’s played, pinned or prefetched."} />
      ) : (
        <ul className="grid gap-2" aria-label="Cached files" data-testid="cache-entries">
          {items.map((e) => {
            const name = entryName(e);
            return (
              <li key={e.id} className="grid min-w-0 gap-2 rounded-xl border bg-background/40 p-3 sm:grid-cols-[minmax(0,1fr)_auto] sm:items-center" data-testid="cache-entry" data-pinned={e.pinned ? "true" : "false"}>
                <div className="grid min-w-0 gap-0.5">
                  <div className="flex min-w-0 flex-wrap items-center gap-2">
                    <span className="min-w-0 text-sm font-medium break-words">{name}</span>
                    {e.pinned && <ToneBadge tone="good">Pinned</ToneBadge>}
                    {e.state !== "ready" && <ToneBadge tone={e.state === "failed" ? "bad" : "warning"}>{STATE_LABELS[e.state]}</ToneBadge>}
                  </div>
                  {e.track && (e.track.artists.length > 0 || e.track.album) && (
                    <span className="text-xs break-words text-muted-foreground">{[e.track.artists.join(", "), e.track.album].filter(Boolean).join(" · ")}</span>
                  )}
                  <span className="text-xs text-muted-foreground">
                    {formatBytes(e.size_bytes)} · {e.hits > 0 ? `used ${formatCount(e.hits)} time${e.hits === 1 ? "" : "s"} from the cache` : "not used from the cache yet"}
                    {e.last_access_at && ` · last used ${formatRelativeTime(e.last_access_at)}`}
                    {cacheReasonLabel(e.reason) && ` · ${cacheReasonLabel(e.reason)}`}
                  </span>
                </div>
                <div className="flex flex-wrap gap-1.5">
                  {e.track ? (
                    e.pinned ? (
                      <Button size="sm" variant="outline" onClick={() => pin.mutate({ entry: e, on: false })} disabled={pin.isPending}>
                        <PinOff aria-hidden /> Unpin{" "}
                        <span className="sr-only">{name}</span>
                      </Button>
                    ) : (
                      <Button size="sm" variant="outline" onClick={() => pin.mutate({ entry: e, on: true })} disabled={pin.isPending}>
                        <Pin aria-hidden /> Pin{" "}
                        <span className="sr-only">{name}</span>
                      </Button>
                    )
                  ) : null}
                  <Button size="sm" variant="ghost" onClick={() => evict.mutate(e)} disabled={evict.isPending || e.state === "downloading"}>
                    <Trash2 aria-hidden /> Evict{" "}
                    <span className="sr-only">{name}</span>
                  </Button>
                </div>
              </li>
            );
          })}
        </ul>
      )}
      {entries.hasNextPage && (
        <Button variant="outline" className="justify-self-start" onClick={() => void entries.fetchNextPage()} disabled={entries.isFetchingNextPage}>
          {entries.isFetchingNextPage ? "Loading…" : "Load more"}
        </Button>
      )}
    </SettingsSection>
  );
}

export function CachePage() {
  return (
    <div className="grid min-w-0 gap-6">
      <PageIntro
        title="Cache"
        description="Copies of remote music kept on this server. They play when a provider is down and save downloads. The cache survives restarts, is never scanned as a library, and never holds music that’s already on this server."
      />
      <Summary />
      <Policies />
      <Entries />
      <CacheSettings />
    </div>
  );
}
