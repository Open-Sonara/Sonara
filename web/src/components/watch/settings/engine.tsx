"use client";

/**
 * Sonara Watch (Phase 37), WE: automatic monitoring (§53.5), off by default. Watch adds rules to Collections'
 * enrollment (`/me/collection-preferences`, `enrollment`): the artists the person follows, their most played artists,
 * listening time and artists they liked in recommendations. A preview lists who the rules would pick now and what
 * would happen (monitored, proposed for confirmation above the server's threshold, or over the person's limit). The
 * other rules, the mode and profile for these artists and the library defaults stay in Collections settings.
 * For people who manage the server (`acquisition.manage` or `system.manage`), the engine's keys of the `watch` settings
 * group below: batched detection, the refresh intervals, back-off after failures, each provider's daily cap, the follow
 * cap and the enrollment threshold (read again, merged and written whole, like every section).
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { type FormEvent, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { NumberInput } from "@/components/ui/fields";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { type CollectionPreferences, type EnrollmentRules, monitoringApi, monitoringKeys } from "@/lib/collections/monitoring";
import { ENROLLMENT_ACTION_LABELS, engineApi, engineKeys, watchEnrollmentProblems, type WatchEnrollmentRules } from "@/lib/watch/engine";
import {
  ENGINE_NUMBER_SETTINGS,
  type EngineDraft,
  engineChanges,
  engineDirty,
  engineDraftFrom,
  type EngineNumberSetting,
  engineProblems,
  type WatchSettingsGroup,
  watchServerSettingsApi,
  watchServerSettingsKey,
} from "@/lib/watch/server-settings";
import type { ProviderStatus } from "@/lib/watch/types";
import type { WatchSettingsPart, WatchSettingsPartProps } from "./types";

type Draft = WatchEnrollmentRules & { enabled: boolean };

/** The person's rules as the server sent them (older servers leave Watch's rules out: they count as off). */
function draftFrom(p: CollectionPreferences): Draft {
  const rules = p.enrollment as EnrollmentRules & Partial<WatchEnrollmentRules>;
  return { enabled: rules.enabled, followed: rules.followed ?? false, recommendations: rules.recommendations ?? false, top_artists: rules.top_artists ?? null, min_minutes: rules.min_minutes ?? null };
}

function OptionalWhole({ label, value, onChange, error, hint, testId }: { label: string; value: number | null; onChange: (v: number | null) => void; error?: string; hint?: string; testId?: string }) {
  return (
    <FormField label={label} optional error={error} hint={hint}>
      {(control) => <NumberInput {...control} value={value} onValueChange={(v) => onChange(Number.isNaN(v) ? null : v)} data-testid={testId} />}
    </FormField>
  );
}

function Candidates({ enabled }: { enabled: boolean }) {
  const query = useQuery({ queryKey: engineKeys.candidates, queryFn: () => engineApi.candidates(), enabled });
  if (!enabled) return <p className="text-sm text-muted-foreground">Turn on automatic monitoring and save to see who the rules would pick.</p>;
  if (query.isPending) return <Skeleton className="h-16 w-full rounded-xl" />;
  if (query.isError) return <ErrorState error={query.error} onRetry={() => void query.refetch()} />;
  const items = query.data.items;
  if (items.length === 0) return <p className="text-sm text-muted-foreground">Your rules pick nobody new right now.</p>;
  return (
    <ul className="grid gap-1.5" data-testid="enrollment-candidates">
      {items.map((c) => (
        <li key={`${c.artist_id ?? c.musicbrainz_artist_id ?? c.name}`} className="flex flex-wrap items-center gap-2 rounded-lg border px-3 py-2 text-sm">
          <span className="min-w-0 flex-1">
            <span className="font-medium">{c.name}</span> <span className="text-muted-foreground">· {c.reason}</span>
          </span>
          <ToneBadge tone={c.action === "enroll" ? "good" : c.action === "propose" ? "neutral" : "warning"}>{ENROLLMENT_ACTION_LABELS[c.action]}</ToneBadge>
        </li>
      ))}
    </ul>
  );
}

function EngineForm({ preferences: p }: { preferences: CollectionPreferences }) {
  const queryClient = useQueryClient();
  const [d, setD] = useState<Draft>(() => draftFrom(p));
  const [errors, setErrors] = useState<Record<string, string>>({});
  const saved = draftFrom(p);
  const dirty = (Object.keys(d) as (keyof Draft)[]).some((k) => d[k] !== saved[k]);
  const off = !p.server.enrollment_enabled || !p.server.monitoring_enabled;
  const set = (patch: Partial<Draft>) => setD((x) => ({ ...x, ...patch }));
  const save = useMutation({
    // The server replaces the enrollment rules as a whole: send Collections' rules back unchanged.
    mutationFn: () => monitoringApi.savePreferences({ enrollment: { ...p.enrollment, ...d } as Partial<EnrollmentRules> }),
    onSuccess: (next) => {
      queryClient.setQueryData(monitoringKeys.preferences, next);
      void queryClient.invalidateQueries({ queryKey: engineKeys.candidates });
      setErrors({});
      toast.success("Automatic monitoring saved.");
    },
    onError: (e) => {
      if (isApiError(e) && Object.keys(e.fields).length) setErrors(Object.fromEntries(Object.entries(e.fields).map(([k, v]) => [k.split(".").pop() ?? k, v[0] ?? "Check this."])));
      else toast.error(errorMessage(e, "Couldn’t save automatic monitoring."));
    },
  });
  const submit = (event: FormEvent) => {
    event.preventDefault();
    const found = watchEnrollmentProblems(d);
    setErrors(found);
    if (Object.keys(found).length === 0) save.mutate();
  };
  const rulesOff = off || !d.enabled;
  return (
    <form onSubmit={submit} className="grid gap-4" data-testid="watch-engine-settings">
      <p className="text-sm text-muted-foreground">
        Sonara can start monitoring artists for you once a day, within your limit ({p.usage.monitored_artists.toLocaleString("en-US")} of {p.server.max_monitored_artists_per_user.toLocaleString("en-US")} monitored artists). When many would start at once it asks you first in the Discovery Inbox. It never picks an artist you stopped monitoring, and it never deletes music.
      </p>
      {off && (
        <p role="status" className="rounded-lg border border-warning/40 bg-warning/10 px-3 py-2 text-sm" data-testid="watch-enrollment-off">
          {p.server.monitoring_enabled ? "Automatic monitoring is turned off on this server." : "Monitoring is turned off on this server."}
        </p>
      )}
      <fieldset disabled={off} className="grid min-w-0 gap-4">
        <legend className="sr-only">Automatic monitoring</legend>
        <div className="divide-y rounded-lg border px-3">
          <SwitchRow title="Monitor artists automatically" description="Off unless you turn it on. Shared with Collections settings." disabled={off} control={(c) => <Switch {...c} checked={d.enabled} disabled={off} onCheckedChange={(v) => set({ enabled: v })} data-testid="watch-enrollment-enabled" />} />
          <SwitchRow title="Artists I follow" description="Including artists outside your library, by their MusicBrainz identity." disabled={rulesOff} control={(c) => <Switch {...c} checked={d.followed} disabled={rulesOff} onCheckedChange={(v) => set({ followed: v })} data-testid="watch-enrollment-followed" />} />
          <SwitchRow title="Artists I liked in recommendations" description="Library artists you marked “Like” or “More like this”." disabled={rulesOff} control={(c) => <Switch {...c} checked={d.recommendations} disabled={rulesOff} onCheckedChange={(v) => set({ recommendations: v })} data-testid="watch-enrollment-recommendations" />} />
        </div>
        <fieldset disabled={rulesOff} className="grid min-w-0 gap-4 sm:grid-cols-2">
          <legend className="sr-only">Listening rules</legend>
          <OptionalWhole label="My most played artists, this many" value={d.top_artists} onChange={(v) => set({ top_artists: v })} error={errors.top_artists} hint="1 to 500, from your listening statistics." testId="watch-enrollment-top" />
          <OptionalWhole label="When I’ve listened to an artist for at least (minutes)" value={d.min_minutes} onChange={(v) => set({ min_minutes: v })} error={errors.min_minutes} hint="Counting every track of the artist." testId="watch-enrollment-minutes" />
        </fieldset>
      </fieldset>
      <p className="text-sm text-muted-foreground">
        Favorites, play counts, playlists, albums and genres, and the mode and profile these artists get, are in{" "}
        <Link href="/collections/settings" className="underline underline-offset-4">
          Collections settings
        </Link>
        .
      </p>
      <div className="flex justify-end">
        <Button type="submit" disabled={save.isPending || !dirty || off} data-testid="watch-engine-save">
          {save.isPending ? "Saving…" : "Save"}
        </Button>
      </div>
      <section aria-labelledby="enrollment-preview-title" className="grid gap-2">
        <h3 id="enrollment-preview-title" className="text-sm font-medium">
          Who your saved rules would pick now
        </h3>
        <Candidates enabled={!off && saved.enabled} />
      </section>
    </form>
  );
}

function PersonalEngine() {
  const allowed = hasPermission(useCurrentUser(), "collections.use");
  const prefs = useQuery({ queryKey: monitoringKeys.preferences, queryFn: monitoringApi.preferences, enabled: allowed, retry: false });
  if (!allowed) return <p className="text-sm text-muted-foreground">Automatic monitoring needs the Collections permission (collections.use).</p>;
  if (prefs.isPending) return <Skeleton className="h-40 w-full rounded-xl" />;
  if (prefs.isError) return <ErrorState error={prefs.error} onRetry={() => void prefs.refetch()} />;
  return <EngineForm key={prefs.dataUpdatedAt} preferences={prefs.data} />;
}

/** The server's answer to a refused save, by the form's keys (`value`: a rule across fields, like the intervals' order). */
function fieldProblems(fields: Record<string, string[]>): Record<string, string> {
  return Object.fromEntries(Object.entries(fields).map(([k, v]) => [k, v[0] ?? "Check this."]));
}

function ServerEngineForm({ group, providers }: { group: WatchSettingsGroup; providers: readonly ProviderStatus[] }) {
  const queryClient = useQueryClient();
  const ids = providers.map((p) => p.provider).filter((id) => id !== "local");
  const names = Object.fromEntries(providers.map((p) => [p.provider, p.name]));
  const saved = engineDraftFrom(group, ids);
  const [d, setD] = useState<EngineDraft>(saved);
  const [problems, setProblems] = useState<Record<string, string>>({});
  const save = useMutation({
    mutationFn: () => watchServerSettingsApi.save(engineChanges(d)),
    onSuccess: (next) => {
      queryClient.setQueryData(watchServerSettingsKey, next);
      void queryClient.invalidateQueries({ queryKey: engineKeys.providers });
      setD(engineDraftFrom(next, ids));
      setProblems({});
      toast.success("Monitoring engine settings saved.");
    },
    onError: (e) => {
      if (isApiError(e) && Object.keys(e.fields).length) setProblems(fieldProblems(e.fields));
      else toast.error(errorMessage(e, "Couldn’t save the monitoring engine settings."));
    },
  });
  const submit = (event: FormEvent) => {
    event.preventDefault();
    const found = engineProblems(d);
    setProblems(found);
    if (Object.keys(found).length === 0) save.mutate();
  };
  const number = (s: EngineNumberSetting, disabled = false) => (
    <FormField key={s.key} label={s.label} hint={s.hint} error={problems[s.key]}>
      {(control) => (
        <NumberInput
          {...control}
          value={d.numbers[s.key]}
          suffix={s.suffix}
          disabled={disabled}
          onValueChange={(v) => setD((x) => ({ ...x, numbers: { ...x.numbers, [s.key]: v } }))}
          data-testid={`watch-engine-${s.key}`}
        />
      )}
    </FormField>
  );
  const overall = problems.value ?? problems.provider_requests_per_day;
  return (
    <form onSubmit={submit} className="grid gap-5 rounded-2xl border p-4" data-testid="watch-engine-server" noValidate>
      <div className="grid gap-1">
        <h3 className="text-sm font-semibold">Monitoring engine (server)</h3>
        <p className="text-sm text-muted-foreground">For everyone on this server. The total of catalog requests a day, the refresh interval people can choose and the monitoring limits are under Server below.</p>
      </div>
      <fieldset className="grid min-w-0 gap-3">
        <legend className="text-sm font-medium">Batched detection</legend>
        <div className="rounded-lg border px-3">
          <SwitchRow
            title="Look for new releases in one daily request"
            description="One ListenBrainz request a day for fresh releases finds monitored artists with something new, so their whole discography is checked only when something changed. It runs only while someone monitors an artist with a MusicBrainz identity."
            control={(c) => <Switch {...c} checked={d.batch_detection} onCheckedChange={(v) => setD((x) => ({ ...x, batch_detection: v }))} data-testid="watch-engine-batch" />}
          />
        </div>
        <div className="grid gap-4 sm:grid-cols-2">{ENGINE_NUMBER_SETTINGS.batch.map((s) => number(s, !d.batch_detection))}</div>
      </fieldset>
      <fieldset className="grid min-w-0 gap-3">
        <legend className="text-sm font-medium">How often a monitored artist is checked</legend>
        <p className="text-sm text-muted-foreground">Each interval is at least as long as the one before it. A monitor’s own shorter refresh interval wins.</p>
        <div className="grid gap-4 sm:grid-cols-2">{ENGINE_NUMBER_SETTINGS.intervals.map((s) => number(s))}</div>
      </fieldset>
      <fieldset className="grid min-w-0 gap-3">
        <legend className="text-sm font-medium">When a check fails</legend>
        <div className="grid gap-4 sm:grid-cols-2">{ENGINE_NUMBER_SETTINGS.failures.map((s) => number(s))}</div>
      </fieldset>
      <fieldset className="grid min-w-0 gap-3" data-testid="watch-engine-provider-caps">
        <legend className="text-sm font-medium">Daily requests per provider</legend>
        <p className="text-sm text-muted-foreground">Within the server’s total. Empty: only the total applies. 0: Watch doesn’t ask that provider.</p>
        {Object.keys(d.caps).length === 0 ? (
          <p className="text-sm text-muted-foreground">No catalog providers on this server.</p>
        ) : (
          <div className="grid gap-4 sm:grid-cols-3">
            {Object.entries(d.caps).map(([id, text]) => (
              <FormField key={id} label={names[id] ?? id} optional error={problems[`caps.${id}`]}>
                {(control) => (
                  <Input
                    {...control}
                    value={text}
                    inputMode="numeric"
                    onChange={(e) => setD((x) => ({ ...x, caps: { ...x.caps, [id]: e.target.value.replace(/[^\d]/g, "") } }))}
                    data-testid={`watch-engine-cap-${id}`}
                  />
                )}
              </FormField>
            ))}
          </div>
        )}
      </fieldset>
      <fieldset className="grid min-w-0 gap-3">
        <legend className="text-sm font-medium">Following and automatic monitoring</legend>
        <div className="grid gap-4 sm:grid-cols-2">{ENGINE_NUMBER_SETTINGS.people.map((s) => number(s))}</div>
      </fieldset>
      {overall && (
        <p role="alert" className="text-sm text-destructive">
          {overall}
        </p>
      )}
      <div className="flex justify-end">
        <Button type="submit" disabled={save.isPending || !engineDirty(d, saved)} data-testid="watch-engine-server-save">
          {save.isPending ? "Saving…" : "Save engine settings"}
        </Button>
      </div>
    </form>
  );
}

function ServerEngineSettings() {
  const group = useQuery({ queryKey: watchServerSettingsKey, queryFn: watchServerSettingsApi.get, retry: false });
  // Which providers get a row: the ones the server knows, plus any already in the map (without the list, the map's).
  const providers = useQuery({ queryKey: engineKeys.providers, queryFn: engineApi.providers, retry: false });
  if (group.isPending || providers.isPending) return <Skeleton className="h-40 w-full rounded-xl" />;
  if (group.isError) return <ErrorState error={group.error} title="Couldn’t load the server’s Watch settings" onRetry={() => void group.refetch()} />;
  return <ServerEngineForm group={group.data} providers={providers.data?.items ?? []} />;
}

function EnginePart({ canManageServer }: WatchSettingsPartProps) {
  return (
    <div className="grid gap-6">
      <PersonalEngine />
      {canManageServer && <ServerEngineSettings />}
    </div>
  );
}

export const Engine: WatchSettingsPart = { available: true, heading: "Automatic monitoring", Component: EnginePart };
