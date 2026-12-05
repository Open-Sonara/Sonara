"use client";

/**
 * Sonara Watch (Phase 37), WD: Release Radar (size, age, refresh, per-artist cap, explicit, suggestions, excluding
 * played, weekly snapshots), the generated playlists to keep, and the Discovery Inbox's relevance weights; for people
 * who manage the server, the Radar defaults in the `watch` settings group (read-modify-write: `PUT /settings/watch`
 * replaces the whole group). Owned by WD.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { NumberInput } from "@/components/ui/fields";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Label } from "@/components/ui/label";
import { ErrorState, ListSkeleton } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { api } from "@/lib/api/client";
import { errorMessage } from "@/lib/api/errors";
import { watchKeys, watchPreferencesApi } from "@/lib/watch/api";
import { DEFAULT_RELEVANCE_WEIGHTS, discoveryKeys, GENERATED_GROUPS, generatedApi, radarApi, RELEVANCE_FACTOR_LABELS, RELEVANCE_ORDER, refreshLabel, type GeneratedPlaylistView, type RadarSettings } from "@/lib/watch/discovery";
import { BUILT_PAGES } from "@/lib/watch/nav";
import type { RelevanceFactor, WatchPreferences, WatchRadarPreferences } from "@/lib/watch/types";
import type { WatchSettingsPart, WatchSettingsPartProps } from "./types";

/** A number field's bounds (the server's). */
export const RADAR_LIMITS = {
  size: [10, 500],
  age_days: [1, 90],
  refresh_hours: [1, 168],
  max_per_artist: [1, 50],
  snapshot_weeks: [1, 104],
} as const;

type Bounded = keyof typeof RADAR_LIMITS;

/** Null for "the server's default" (an empty field), else the number if it's a whole number within bounds. */
export function checkNumber(key: Bounded, value: number | null, optional: boolean): { value: number | null; error: string | null } {
  const [min, max] = RADAR_LIMITS[key];
  if (value === null || Number.isNaN(value)) return optional ? { value: null, error: null } : { value: null, error: `A number from ${min} to ${max}` };
  if (!Number.isInteger(value) || value < min || value > max) return { value, error: `A whole number from ${min} to ${max}` };
  return { value, error: null };
}

const invalidateRadar = (queryClient: ReturnType<typeof useQueryClient>) => {
  void queryClient.invalidateQueries({ queryKey: watchKeys.preferences });
  void queryClient.invalidateQueries({ queryKey: watchKeys.radar });
  void queryClient.invalidateQueries({ queryKey: watchKeys.playlists });
};

function RadarForm({ prefs, settings }: { prefs: WatchPreferences; settings: RadarSettings }) {
  const queryClient = useQueryClient();
  const [draft, setDraft] = useState<WatchRadarPreferences>(prefs.radar);
  const set = <K extends keyof WatchRadarPreferences>(key: K, value: WatchRadarPreferences[K]) => setDraft((d) => ({ ...d, [key]: value }));
  const toggle = useMutation({
    mutationFn: (enabled: boolean) => generatedApi.set("release_radar", { enabled, keep: true, refresh_hours: prefs.radar.refresh_hours }),
    onSuccess: (_, enabled) => {
      setDraft((d) => ({ ...d, enabled }));
      invalidateRadar(queryClient);
      toast.success(enabled ? "Release Radar is on" : "Release Radar is off; its playlist stays as an ordinary smart playlist");
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t change Release Radar.")),
  });
  const save = useMutation({
    mutationFn: (radar: WatchRadarPreferences) => watchPreferencesApi.update({ radar }),
    onSuccess: (next) => {
      setDraft(next.radar);
      invalidateRadar(queryClient);
      toast.success("Release Radar settings saved");
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t save the Release Radar settings.")),
  });
  const size = checkNumber("size", draft.size, true);
  const age = checkNumber("age_days", draft.age_days, true);
  const refresh = checkNumber("refresh_hours", draft.refresh_hours, true);
  const perArtist = checkNumber("max_per_artist", draft.max_per_artist, false);
  const weeks = checkNumber("snapshot_weeks", draft.snapshot_weeks, true);
  const invalid = [size, age, refresh, perArtist, weeks].some((c) => c.error);
  const server = settings.server;
  return (
    <div className="grid gap-3" data-testid="radar-settings">
      <h3 className="text-sm font-semibold">Release Radar</h3>
      <SwitchRow
        title="Keep a Release Radar playlist"
        description="New music in your library from the artists you follow and monitor, refreshed on its own."
        className="py-0"
        control={(p) => <Switch {...p} checked={draft.enabled} disabled={toggle.isPending} onCheckedChange={(v) => toggle.mutate(v)} />}
      />
      <form
        className="grid gap-3"
        onSubmit={(event) => {
          event.preventDefault();
          if (!invalid) save.mutate(draft);
        }}
      >
        <div className="grid gap-3 sm:grid-cols-2">
          <FormField label="Tracks at most" hint={`Empty: the server’s ${server.size}.`} error={size.error} optional>
            {(p) => <NumberInput {...p} value={draft.size} onValueChange={(v) => set("size", Number.isNaN(v) ? null : v)} placeholder={String(server.size)} />}
          </FormField>
          <FormField label="Released in the last" hint={`Empty: the server’s ${server.age_days} days.`} error={age.error} optional>
            {(p) => <NumberInput {...p} value={draft.age_days} onValueChange={(v) => set("age_days", Number.isNaN(v) ? null : v)} placeholder={String(server.age_days)} suffix="days" />}
          </FormField>
          <FormField label="Refresh every" hint={`Empty: the server’s ${server.refresh_hours} hours.`} error={refresh.error} optional>
            {(p) => <NumberInput {...p} value={draft.refresh_hours} onValueChange={(v) => set("refresh_hours", Number.isNaN(v) ? null : v)} placeholder={String(server.refresh_hours)} suffix="hours" />}
          </FormField>
          <FormField label="Tracks per artist at most" error={perArtist.error}>
            {(p) => <NumberInput {...p} value={draft.max_per_artist} onValueChange={(v) => set("max_per_artist", v)} />}
          </FormField>
        </div>
        <div className="grid divide-y">
          <SwitchRow title="Include explicit tracks" control={(p) => <Switch {...p} checked={draft.explicit} onCheckedChange={(v) => set("explicit", v)} />} />
          <SwitchRow title="Leave out what you’ve played" control={(p) => <Switch {...p} checked={draft.exclude_played} onCheckedChange={(v) => set("exclude_played", v)} />} />
          <SwitchRow
            title="Show new music that isn’t in your library"
            description={`Listed beside the playlist, never in it. ${settings.external_playback.reason}`}
            control={(p) => <Switch {...p} checked={draft.include_suggestions} onCheckedChange={(v) => set("include_suggestions", v)} />}
          />
          <SwitchRow
            title="Keep a copy of each week’s Radar"
            description="Saved as a playlist of yours, and deleted once it’s older than the weeks below."
            control={(p) => <Switch {...p} checked={draft.snapshots} onCheckedChange={(v) => set("snapshots", v)} />}
          />
        </div>
        {draft.snapshots && (
          <FormField label="Keep weekly copies for" hint={`Empty: the server’s ${server.snapshot_weeks} weeks.`} error={weeks.error} optional className="sm:max-w-xs">
            {(p) => <NumberInput {...p} value={draft.snapshot_weeks} onValueChange={(v) => set("snapshot_weeks", Number.isNaN(v) ? null : v)} placeholder={String(server.snapshot_weeks)} suffix="weeks" />}
          </FormField>
        )}
        <p className="text-[0.8rem] text-muted-foreground">Recordings you told Discover you’re not interested in, or ignored in the Discovery Inbox, never come back.</p>
        <div>
          <Button type="submit" disabled={invalid || save.isPending}>
            {save.isPending ? "Saving…" : "Save Radar settings"}
          </Button>
        </div>
      </form>
    </div>
  );
}

function GeneratedRow({ item, onChange, busy }: { item: GeneratedPlaylistView; onChange: (item: GeneratedPlaylistView, change: { enabled: boolean; distinct_recordings?: boolean }) => void; busy: boolean }) {
  return (
    <li className="grid gap-1 py-3" data-testid="generated-playlist" data-key={item.key}>
      <SwitchRow
        title={item.label}
        description={item.available ? item.description : `${item.description} Not available on this server: ${item.reason ?? "a rule it needs is missing"}.`}
        className="py-0"
        disabled={!item.available}
        control={(p) => <Switch {...p} checked={item.enabled} disabled={busy || (!item.available && !item.enabled)} onCheckedChange={(v) => onChange(item, { enabled: v })} />}
      />
      {item.enabled && (
        <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-[0.8rem] text-muted-foreground">
          {item.playlist_id && (
            <Link href={`/playlists/${item.playlist_id}`} className="text-foreground underline underline-offset-4">
              Open “{item.label}”
            </Link>
          )}
          <span>{refreshLabel(item.refresh_hours)}</span>
          <span className="flex items-center gap-2">
            <Checkbox id={`distinct-${item.key}`} checked={item.distinct_recordings} disabled={busy} onCheckedChange={(v) => onChange(item, { enabled: true, distinct_recordings: v === true })} />
            <Label htmlFor={`distinct-${item.key}`} className="text-[0.8rem] font-normal">
              List each recording once
            </Label>
          </span>
        </div>
      )}
    </li>
  );
}

function GeneratedPlaylists() {
  const queryClient = useQueryClient();
  const list = useQuery({ queryKey: discoveryKeys.generated, queryFn: generatedApi.list });
  const change = useMutation({
    mutationFn: ({ item, enabled, distinct_recordings }: { item: GeneratedPlaylistView; enabled: boolean; distinct_recordings?: boolean }) =>
      generatedApi.set(item.key, { enabled, keep: true, refresh_hours: item.refresh_hours, distinct_recordings }),
    onSuccess: (view, v) => {
      void queryClient.invalidateQueries({ queryKey: watchKeys.playlists });
      void queryClient.invalidateQueries({ queryKey: watchKeys.preferences });
      if (v.enabled !== v.item.enabled) toast.success(view.enabled ? `“${view.label}” is on` : `“${view.label}” is off; its playlist stays as an ordinary smart playlist`);
      else toast.success("Saved");
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t change that playlist.")),
  });
  const videos = BUILT_PAGES.has("videos");
  return (
    <div className="grid gap-2" data-testid="generated-playlists">
      <h3 className="text-sm font-semibold">Playlists Watch keeps for you</h3>
      <p className="text-[0.8rem] text-muted-foreground">Smart playlists of new music in your library, refreshed as it changes. They’re yours: rename, share or change them like any smart playlist. Turning one off keeps its playlist; delete it from your playlists if you don’t want it.</p>
      {list.isPending ? (
        <ListSkeleton rows={3} />
      ) : list.isError ? (
        <ErrorState error={list.error} title="Couldn’t load the generated playlists" onRetry={() => void list.refetch()} />
      ) : (
        GENERATED_GROUPS.map((group) => (
          <section key={group.heading} aria-label={group.heading} className="grid gap-0">
            <h4 className="pt-2 text-[0.8rem] font-medium text-muted-foreground uppercase">{group.heading}</h4>
            <ul className="grid divide-y">
              {list.data.items
                .filter((i) => group.keys.includes(i.key))
                .map((item) => (
                  <GeneratedRow key={item.key} item={item} busy={change.isPending} onChange={(i, c) => change.mutate({ item: i, ...c })} />
                ))}
            </ul>
          </section>
        ))
      )}
      <p className="text-[0.8rem] text-muted-foreground" data-testid="new-music-videos">
        New music videos aren’t tracks, so they have no playlist:{" "}
        {videos ? (
          <Link href="/watch/videos" className="text-foreground underline underline-offset-4">
            find them in Music videos
          </Link>
        ) : (
          "they’ll be listed in Watch’s music videos page once it’s available on this server"
        )}
        .
      </p>
    </div>
  );
}

function Relevance({ prefs }: { prefs: WatchPreferences }) {
  const queryClient = useQueryClient();
  const initial = (): Record<RelevanceFactor, number> => ({ ...DEFAULT_RELEVANCE_WEIGHTS, ...prefs.relevance_weights }) as Record<RelevanceFactor, number>;
  const [draft, setDraft] = useState<Record<RelevanceFactor, number>>(initial);
  const save = useMutation({
    mutationFn: (weights: Partial<Record<RelevanceFactor, number>>) => watchPreferencesApi.update({ relevance_weights: weights }),
    onSuccess: (next) => {
      setDraft({ ...DEFAULT_RELEVANCE_WEIGHTS, ...next.relevance_weights } as Record<RelevanceFactor, number>);
      void queryClient.invalidateQueries({ queryKey: watchKeys.preferences });
      void queryClient.invalidateQueries({ queryKey: watchKeys.discoveries });
      toast.success("Saved");
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t save the weights.")),
  });
  const errors = Object.fromEntries(RELEVANCE_ORDER.map((f) => [f, Number.isNaN(draft[f]) || draft[f] < 0 || draft[f] > 5 ? "From 0 to 5" : null])) as Record<RelevanceFactor, string | null>;
  const invalid = Object.values(errors).some(Boolean);
  return (
    <form
      className="grid gap-3"
      data-testid="relevance-weights"
      onSubmit={(event) => {
        event.preventDefault();
        if (!invalid) save.mutate(draft);
      }}
    >
      <h3 className="text-sm font-semibold">How the Discovery Inbox orders by relevance</h3>
      <p className="text-[0.8rem] text-muted-foreground">
        Anything you monitor yourself always comes before suggestions, unless “What you monitor” is 0. Within each, these weights (0 to 5) decide the order; popularity never counts.
        {!prefs.personalization && " Personalization is off in your preferences, so what you play and like doesn’t count and isn’t shown as a reason."}
      </p>
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
        {RELEVANCE_ORDER.map((factor) => {
          const { label, listening } = RELEVANCE_FACTOR_LABELS[factor];
          const off = listening && !prefs.personalization;
          return (
            <FormField key={factor} label={label} error={errors[factor]} hint={off ? "Not used while personalization is off." : undefined}>
              {(p) => <NumberInput {...p} value={draft[factor]} disabled={off} onValueChange={(v) => setDraft((d) => ({ ...d, [factor]: v }))} />}
            </FormField>
          );
        })}
      </div>
      <div className="flex flex-wrap gap-2">
        <Button type="submit" disabled={invalid || save.isPending}>
          {save.isPending ? "Saving…" : "Save weights"}
        </Button>
        <Button type="button" variant="ghost" disabled={save.isPending} onClick={() => save.mutate({})}>
          Use the defaults
        </Button>
      </div>
    </form>
  );
}

const SERVER_KEYS = [
  { key: "radar_size", label: "Tracks at most", bound: "size", suffix: undefined },
  { key: "radar_age_days", label: "Released in the last", bound: "age_days", suffix: "days" },
  { key: "radar_refresh_hours", label: "Refresh every", bound: "refresh_hours", suffix: "hours" },
  { key: "snapshot_keep_weeks", label: "Keep weekly copies for", bound: "snapshot_weeks", suffix: "weeks" },
] as const;

type ServerKey = (typeof SERVER_KEYS)[number]["key"];

function ServerDefaults() {
  const queryClient = useQueryClient();
  const group = useQuery({ queryKey: ["settings", "watch"], queryFn: () => api.get<Record<string, unknown>>("/settings/watch") });
  const [draft, setDraft] = useState<Partial<Record<ServerKey, number>>>({});
  const save = useMutation({
    // The group is replaced whole: read it again, change only these keys, send everything back.
    mutationFn: async (changes: Partial<Record<ServerKey, number>>) => {
      const current = await api.get<Record<string, unknown>>("/settings/watch");
      return api.put<Record<string, unknown>>("/settings/watch", { ...current, ...changes });
    },
    onSuccess: (next) => {
      queryClient.setQueryData(["settings", "watch"], next);
      setDraft({});
      void queryClient.invalidateQueries({ queryKey: watchKeys.radar });
      toast.success("Server defaults saved");
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t save the server defaults.")),
  });
  if (group.isPending) return <ListSkeleton rows={1} />;
  if (group.isError) return <ErrorState error={group.error} title="Couldn’t load the server’s Watch settings" onRetry={() => void group.refetch()} />;
  const value = (key: ServerKey): number => draft[key] ?? (typeof group.data[key] === "number" ? (group.data[key] as number) : Number.NaN);
  const errors = Object.fromEntries(SERVER_KEYS.map((k) => [k.key, checkNumber(k.bound, value(k.key), false).error])) as Record<ServerKey, string | null>;
  const invalid = Object.values(errors).some(Boolean);
  return (
    <form
      className="grid gap-3"
      data-testid="radar-server-defaults"
      onSubmit={(event) => {
        event.preventDefault();
        if (!invalid) save.mutate(Object.fromEntries(SERVER_KEYS.map((k) => [k.key, value(k.key)])));
      }}
    >
      <h3 className="text-sm font-semibold">Release Radar defaults for everyone</h3>
      <p className="text-[0.8rem] text-muted-foreground">Used by people who leave a Radar setting empty.</p>
      <div className="grid gap-3 sm:grid-cols-2">
        {SERVER_KEYS.map((k) => (
          <FormField key={k.key} label={k.label} error={errors[k.key]}>
            {(p) => <NumberInput {...p} value={value(k.key)} suffix={k.suffix} onValueChange={(v) => setDraft((d) => ({ ...d, [k.key]: v }))} />}
          </FormField>
        ))}
      </div>
      <div>
        <Button type="submit" disabled={invalid || save.isPending || Object.keys(draft).length === 0}>
          {save.isPending ? "Saving…" : "Save server defaults"}
        </Button>
      </div>
    </form>
  );
}

function DiscoveryPart({ canManageServer }: WatchSettingsPartProps) {
  const prefs = useQuery({ queryKey: watchKeys.preferences, queryFn: watchPreferencesApi.get });
  const radar = useQuery({ queryKey: discoveryKeys.radar, queryFn: radarApi.get });
  if (prefs.isPending || radar.isPending) return <ListSkeleton rows={3} />;
  if (prefs.isError) return <ErrorState error={prefs.error} title="Couldn’t load your Watch preferences" onRetry={() => void prefs.refetch()} />;
  if (radar.isError) return <ErrorState error={radar.error} title="Couldn’t load Release Radar" onRetry={() => void radar.refetch()} />;
  return (
    <div className="grid gap-6 rounded-xl border p-4" data-testid="discovery-settings">
      <RadarForm key={JSON.stringify(prefs.data.radar)} prefs={prefs.data} settings={radar.data.settings} />
      <GeneratedPlaylists />
      <Relevance key={`${JSON.stringify(prefs.data.relevance_weights)}:${prefs.data.personalization}`} prefs={prefs.data} />
      {canManageServer && <ServerDefaults />}
    </div>
  );
}

export const Discovery: WatchSettingsPart = { available: true, heading: "Release Radar and discoveries", Component: DiscoveryPart };
