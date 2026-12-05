"use client";

/**
 * Sonara Watch (Phase 37), WE: automatic monitoring (§53.5), off by default. Watch adds rules to Collections'
 * enrollment (`/me/collection-preferences`, `enrollment`): the artists the person follows, their most played artists,
 * listening time and artists they liked in recommendations. A preview lists who the rules would pick now and what
 * would happen (monitored, proposed for confirmation above the server's threshold, or over the person's limit). The
 * other rules, the mode and profile for these artists and the library defaults stay in Collections settings.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { type FormEvent, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { NumberInput } from "@/components/ui/fields";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { type CollectionPreferences, type EnrollmentRules, monitoringApi, monitoringKeys } from "@/lib/collections/monitoring";
import { ENROLLMENT_ACTION_LABELS, engineApi, engineKeys, watchEnrollmentProblems, type WatchEnrollmentRules } from "@/lib/watch/engine";
import type { WatchSettingsPart } from "./types";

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

function EnginePart() {
  const allowed = hasPermission(useCurrentUser(), "collections.use");
  const prefs = useQuery({ queryKey: monitoringKeys.preferences, queryFn: monitoringApi.preferences, enabled: allowed, retry: false });
  if (!allowed) return <p className="text-sm text-muted-foreground">Automatic monitoring needs the Collections permission (collections.use).</p>;
  if (prefs.isPending) return <Skeleton className="h-40 w-full rounded-xl" />;
  if (prefs.isError) return <ErrorState error={prefs.error} onRetry={() => void prefs.refetch()} />;
  return <EngineForm key={prefs.dataUpdatedAt} preferences={prefs.data} />;
}

export const Engine: WatchSettingsPart = { available: true, heading: "Automatic monitoring", Component: EnginePart };
