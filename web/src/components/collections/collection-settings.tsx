"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useState, type FormEvent } from "react";
import { toast } from "sonner";
import { SettingsSection } from "@/components/settings/settings-section";
import { Button } from "@/components/ui/button";
import { ListTextarea, NumberInput } from "@/components/ui/fields";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { playlistsApi } from "@/lib/api/endpoints";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { collectionKeys } from "@/lib/collections/api";
import {
  ACQUISITION_LABELS,
  CHOOSABLE_MODES,
  type CollectionPreferences,
  type CollectionServerSettings,
  DIGEST_LABELS,
  type DigestFrequency,
  enrollmentProblems,
  type EnrollmentRules,
  MODE_LABELS,
  monitoringApi,
  monitoringKeys,
  type MonitoringDefaults,
  profilesApi,
  RELEASE_TYPE_LABELS,
  SERVER_NUMBER_FIELDS,
  serverSettingsProblems,
} from "@/lib/collections/monitoring";
import { AcquisitionSelect, CheckboxGroup, LabelledSelect, ModeSelect, ProfileSelect, RELEASE_TYPE_OPTIONS, TriSelect } from "./monitoring-fields";
import { SectionIntro } from "./section-intro";

const SERVER_DEFAULT = "server";

interface PrefsDraft {
  digest_frequency: DigestFrequency | null;
  events: Record<string, boolean>;
  defaults: MonitoringDefaults;
  default_profile_id: string | null;
  enrollment: EnrollmentRules;
}

function draftFrom(p: CollectionPreferences): PrefsDraft {
  return {
    digest_frequency: p.digest_frequency,
    events: Object.fromEntries(p.events.map((e) => [e.key, e.enabled])),
    defaults: { ...p.defaults },
    default_profile_id: p.default_profile_id,
    enrollment: { ...p.enrollment, playlist_ids: [...p.enrollment.playlist_ids], genres: [...p.enrollment.genres] },
  };
}

function OptionalWhole({ label, value, onChange, error, hint }: { label: string; value: number | null; onChange: (v: number | null) => void; error?: string; hint?: string }) {
  return (
    <FormField label={label} optional error={error} hint={hint}>
      {(control) => <NumberInput {...control} value={value} onValueChange={(v) => onChange(Number.isNaN(v) ? null : v)} />}
    </FormField>
  );
}

/** "Your preferences": digests and events, library defaults, the default profile and automatic enrollment. */
export function PreferencesForm({ preferences: p }: { preferences: CollectionPreferences }) {
  const queryClient = useQueryClient();
  const [d, setD] = useState<PrefsDraft>(() => draftFrom(p));
  const [errors, setErrors] = useState<Record<string, string>>({});
  const profiles = useQuery({ queryKey: monitoringKeys.profiles, queryFn: profilesApi.list, retry: false });
  const playlists = useQuery({ queryKey: ["playlists", "index"], queryFn: playlistsApi.list, retry: false });
  const own = (playlists.data?.playlists ?? []).filter((pl) => pl.is_owner);
  const save = useMutation({
    mutationFn: () => monitoringApi.savePreferences({ digest_frequency: d.digest_frequency, events: d.events, defaults: d.defaults, default_profile_id: d.default_profile_id, enrollment: d.enrollment }),
    onSuccess: (saved) => {
      queryClient.setQueryData(monitoringKeys.preferences, saved);
      void queryClient.invalidateQueries({ queryKey: collectionKeys.all });
      toast.success("Collections preferences saved.");
    },
    onError: (e) => {
      if (isApiError(e) && Object.keys(e.fields).length) setErrors(Object.fromEntries(Object.entries(e.fields).map(([k, v]) => [k.split(".").pop() ?? k, v[0] ?? "Check this."])));
      else toast.error(errorMessage(e, "Couldn’t save your preferences."));
    },
  });
  const submit = (event: FormEvent) => {
    event.preventDefault();
    const found = enrollmentProblems(d.enrollment);
    setErrors(found);
    if (Object.keys(found).length === 0) save.mutate();
  };
  const setDefaults = (patch: Partial<MonitoringDefaults>) => setD((x) => ({ ...x, defaults: { ...x.defaults, ...patch } }));
  const setEnrollment = (patch: Partial<EnrollmentRules>) => setD((x) => ({ ...x, enrollment: { ...x.enrollment, ...patch } }));
  const digestsOff = p.server.digest_frequency === "off";
  const serverDigest: DigestFrequency = p.server.digest_frequency === "off" ? "instant" : p.server.digest_frequency;
  const enrollmentOff = !p.server.enrollment_enabled || !p.server.monitoring_enabled;
  const md = p.server.monitoring_defaults;
  const typesChosen = Array.isArray(d.defaults.release_types);
  const dirty = JSON.stringify(d) !== JSON.stringify(draftFrom(p));

  return (
    <form onSubmit={submit} noValidate className="grid gap-5" data-testid="collection-preferences">
      <SettingsSection title="Notifications" description="Collections notifications arrive as they happen or as one digest that counts what happened in your collections.">
        <LabelledSelect label="Frequency" hint={digestsOff ? "Digests are off on this server, so notifications arrive as they happen." : `Now: ${DIGEST_LABELS[p.effective_digest_frequency].toLowerCase()}.`}>
          {({ id, hintId }) => (
            <Select value={d.digest_frequency ?? SERVER_DEFAULT} onValueChange={(v) => setD((x) => ({ ...x, digest_frequency: v === SERVER_DEFAULT ? null : (v as DigestFrequency) }))} disabled={digestsOff}>
              <SelectTrigger id={id} aria-describedby={hintId} className="w-full min-w-0 sm:w-72" data-testid="preferences-digest">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value={SERVER_DEFAULT}>Server default ({DIGEST_LABELS[serverDigest].toLowerCase()})</SelectItem>
                {(Object.keys(DIGEST_LABELS) as DigestFrequency[]).map((f) => (
                  <SelectItem key={f} value={f}>
                    {DIGEST_LABELS[f]}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          )}
        </LabelledSelect>
        <CheckboxGroup
          legend="Notify me about"
          options={p.events.map((e) => ({ value: e.key, label: e.label }))}
          value={Object.entries(d.events)
            .filter(([, on]) => on)
            .map(([k]) => k)}
          onChange={(on) => setD((x) => ({ ...x, events: Object.fromEntries(p.events.map((e) => [e.key, on.includes(e.key)])) }))}
          columns="sm:grid-cols-2"
          testId="preferences-events"
        />
        <p className="text-[0.8rem] text-muted-foreground" data-testid="preferences-release-news">
          News about new and upcoming releases of the artists you follow or monitor comes from Sonara Watch: choose it in{" "}
          <Link href="/watch/notifications" className="underline underline-offset-4">
            Watch notifications
          </Link>
          .
        </p>
      </SettingsSection>

      <SettingsSection title="Library defaults" description="What monitoring uses when an artist, release or its profile doesn’t say. Anything not set here comes from the server.">
        <div className="grid gap-4 sm:grid-cols-2">
          <ModeSelect value={d.defaults.mode ?? null} onChange={(v) => setDefaults({ mode: v })} modes={CHOOSABLE_MODES} inheritLabel={`Server default (${MODE_LABELS[md.mode] ?? md.mode})`} testId="preferences-mode" />
          <AcquisitionSelect value={d.defaults.acquisition_mode ?? null} onChange={(v) => setDefaults({ acquisition_mode: v })} inheritLabel={`Server default (${ACQUISITION_LABELS[md.acquisition_mode] ?? md.acquisition_mode})`} />
          <TriSelect label="Existing discography" value={d.defaults.existing} onChange={(v) => setDefaults({ existing: v })} inheritLabel="From the mode" />
          <TriSelect label="Future releases" value={d.defaults.future} onChange={(v) => setDefaults({ future: v })} inheritLabel="From the mode" />
          <TriSelect label="Alternative recordings" value={d.defaults.alternatives} onChange={(v) => setDefaults({ alternatives: v })} inheritLabel={`Server default (${md.alternatives ? "on" : "off"})`} />
          <TriSelect label="Music videos" value={d.defaults.videos} onChange={(v) => setDefaults({ videos: v })} inheritLabel={`Server default (${md.videos ? "on" : "off"})`} />
          <TriSelect label="Notify about new releases" value={d.defaults.notify} onChange={(v) => setDefaults({ notify: v })} inheritLabel={`Server default (${md.notify ? "on" : "off"})`} />
          <ProfileSelect label="Default profile" value={d.default_profile_id} onChange={(v) => setD((x) => ({ ...x, default_profile_id: v }))} profiles={profiles.data?.items ?? []} noneLabel="No default profile" testId="preferences-profile" />
        </div>
        <div className="rounded-lg border px-3">
          <SwitchRow
            title="Choose the release types"
            description={`Off: the server’s (${md.release_types.map((t) => RELEASE_TYPE_LABELS[t] ?? t).join(", ") || "none"}).`}
            control={(c) => <Switch {...c} checked={typesChosen} onCheckedChange={(on) => setDefaults({ release_types: on ? [...md.release_types] : null })} />}
          />
        </div>
        {typesChosen && <CheckboxGroup legend="Release types" options={RELEASE_TYPE_OPTIONS} value={d.defaults.release_types ?? []} onChange={(v) => setDefaults({ release_types: v })} />}
      </SettingsSection>

      <SettingsSection
        title="Automatic monitoring"
        description="Sonara can start monitoring artists for you once a day, within your limit of monitored artists. It never picks an artist you stopped monitoring or unfollowed, and it never deletes music."
      >
        {enrollmentOff && (
          <p role="status" className="rounded-lg border border-warning/40 bg-warning/10 px-3 py-2 text-sm" data-testid="enrollment-off">
            {p.server.monitoring_enabled ? "Automatic monitoring is turned off on this server." : "Monitoring is turned off on this server."} An administrator can turn it on below, under Server settings.
          </p>
        )}
        <fieldset disabled={enrollmentOff} className="grid min-w-0 gap-4">
          <legend className="sr-only">Rules</legend>
          <div className="divide-y rounded-lg border px-3">
            <SwitchRow title="Monitor artists automatically" description="Off unless you turn it on." disabled={enrollmentOff} control={(c) => <Switch {...c} checked={d.enrollment.enabled} disabled={enrollmentOff} onCheckedChange={(v) => setEnrollment({ enabled: v })} data-testid="enrollment-enabled" />} />
            <SwitchRow title="Artists I add to my favorites" disabled={enrollmentOff || !d.enrollment.enabled} control={(c) => <Switch {...c} checked={d.enrollment.favorites} disabled={enrollmentOff || !d.enrollment.enabled} onCheckedChange={(v) => setEnrollment({ favorites: v })} />} />
          </div>
          <fieldset disabled={enrollmentOff || !d.enrollment.enabled} className="grid min-w-0 gap-4">
            <legend className="sr-only">Enrollment rules</legend>
            <div className="grid gap-4 sm:grid-cols-2">
              <OptionalWhole label="When I’ve played an artist at least" value={d.enrollment.min_plays} onChange={(v) => setEnrollment({ min_plays: v })} error={errors.min_plays} hint="Times, counting every track of the artist." />
              <OptionalWhole label="When the library has at least this many of their albums" value={d.enrollment.min_albums} onChange={(v) => setEnrollment({ min_albums: v })} error={errors.min_albums} hint="2 to 100 albums." />
              <ModeSelect label="Mode for these artists" value={d.enrollment.mode} onChange={(v) => setEnrollment({ mode: v })} modes={CHOOSABLE_MODES} inheritLabel="My library default" />
              <ProfileSelect label="Profile for these artists" value={d.enrollment.profile_id} onChange={(v) => setEnrollment({ profile_id: v })} profiles={profiles.data?.items ?? []} noneLabel="My default profile" />
            </div>
            {own.length > 0 ? (
              <CheckboxGroup legend="Artists in these playlists" hint="Your own playlists, at most 20." options={own.map((pl) => ({ value: pl.id, label: pl.name }))} value={d.enrollment.playlist_ids} onChange={(v) => setEnrollment({ playlist_ids: v })} columns="sm:grid-cols-2" />
            ) : (
              <p className="text-sm text-muted-foreground">You have no playlists of your own to choose from.</p>
            )}
            {errors.playlist_ids && <p className="text-[0.8rem] text-destructive">{errors.playlist_ids}</p>}
            <FormField label="Artists in these genres" optional error={errors.genres} hint="One genre per line, at most 20. An artist counts with at least 3 tracks in one of them.">
              {(control) => <ListTextarea {...control} value={d.enrollment.genres} onValueChange={(v) => setEnrollment({ genres: v })} rows={3} />}
            </FormField>
            <p className="text-[0.8rem] text-muted-foreground">
              Workflows can monitor artists too, with the Sonara Flow actions in{" "}
              <Link href="/flow" className="underline underline-offset-4">
                Automations
              </Link>
              .
            </p>
          </fieldset>
        </fieldset>
      </SettingsSection>

      <div className="flex justify-end">
        <Button type="submit" disabled={save.isPending || !dirty} data-testid="preferences-save">
          {save.isPending ? "Saving…" : "Save preferences"}
        </Button>
      </div>
    </form>
  );
}

function yesNo(v: boolean) {
  return v ? "On" : "Off";
}

/** Everyone sees the server's limits; changing them needs acquisition.manage (the form below). */
export function ServerLimits({ preferences: p }: { preferences: CollectionPreferences }) {
  const s = p.server;
  const rows: [string, string][] = [
    ["Collections", yesNo(s.enabled)],
    ["Monitoring", yesNo(s.monitoring_enabled)],
    ["Automatic acquisition", yesNo(s.auto_acquire_enabled)],
    ["Automatic monitoring", yesNo(s.enrollment_enabled)],
    ["Digests", s.digest_frequency === "off" ? "Off" : DIGEST_LABELS[s.digest_frequency]],
    ["Catalog checked every", `${s.refresh_interval_hours} hours`],
    ["Collections per person", `${p.usage.collections} of ${s.max_collections_per_user} used`],
    ["Monitored artists per person", `${p.usage.monitored_artists} of ${s.max_monitored_artists_per_user} used`],
    ["Monitored releases per person", `${p.usage.monitored_releases} of ${s.max_monitored_releases_per_user} used`],
    ["Automatic acquisitions per person", `${s.max_auto_acquisitions_per_user_day} a day, ${s.max_auto_acquisitions_per_user_week} a week`],
    ["Storage for collection acquisitions", s.max_storage_gb > 0 ? `${s.max_storage_gb} GB` : "No extra limit"],
    ["Default mode", MODE_LABELS[s.monitoring_defaults.mode] ?? s.monitoring_defaults.mode],
  ];
  return (
    <dl className="grid gap-x-6 gap-y-2 text-sm sm:grid-cols-[minmax(0,1fr)_auto]" data-testid="server-limits">
      {rows.map(([label, value]) => (
        <div key={label} className="contents">
          <dt className="text-muted-foreground">{label}</dt>
          <dd className="tabular-nums">{value}</dd>
        </div>
      ))}
    </dl>
  );
}

/** The settings group `collections` for people with acquisition.manage. */
export function ServerSettingsForm({ initial }: { initial: CollectionServerSettings }) {
  const queryClient = useQueryClient();
  const [s, setS] = useState<CollectionServerSettings>(initial);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const save = useMutation({
    mutationFn: () => monitoringApi.saveServerSettings(s),
    onSuccess: (saved) => {
      queryClient.setQueryData(monitoringKeys.serverSettings, saved);
      setS(saved);
      void queryClient.invalidateQueries({ queryKey: collectionKeys.all });
      toast.success("Collections settings saved.");
    },
    onError: (e) => {
      if (isApiError(e) && Object.keys(e.fields).length) setErrors(Object.fromEntries(Object.entries(e.fields).map(([k, v]) => [k.split(".").pop() ?? k, v[0] ?? "Check this."])));
      else toast.error(errorMessage(e, "Couldn’t save the settings."));
    },
  });
  const submit = (event: FormEvent) => {
    event.preventDefault();
    const found = serverSettingsProblems(s);
    setErrors(found);
    if (Object.keys(found).length === 0) save.mutate();
  };
  const set = (patch: Partial<CollectionServerSettings>) => setS((x) => ({ ...x, ...patch }));
  const md = s.monitoring_defaults;
  const setMd = (patch: Partial<NonNullable<CollectionServerSettings["monitoring_defaults"]>>) => md && set({ monitoring_defaults: { ...md, ...patch } });
  const switches: [keyof CollectionServerSettings & string, string, string][] = [
    ["enabled", "Collections", "Off: nobody can create collections and no Collections work runs; existing ones stay readable."],
    ["monitoring_enabled", "Monitoring", "Checks the catalogs of monitored artists and releases on a schedule."],
    ["auto_acquire_enabled", "Automatic acquisition", "Lets collections set to Automatic download from authorized sources, within the limits below."],
    ["enrollment_enabled", "Automatic monitoring", "Lets people turn on rules that monitor artists for them."],
  ];
  return (
    <form onSubmit={submit} noValidate className="grid gap-5" data-testid="server-settings">
      <div className="divide-y rounded-lg border px-3">
        {switches.map(([key, title, description]) => (
          <SwitchRow key={key} title={title} description={description} control={(c) => <Switch {...c} checked={Boolean(s[key])} onCheckedChange={(v) => set({ [key]: v })} />} />
        ))}
      </div>
      <LabelledSelect label="Digests by default" hint="People who didn’t choose get this. Off: notifications arrive as they happen for everyone.">
        {({ id, hintId }) => (
          <Select value={s.digest_frequency} onValueChange={(v) => set({ digest_frequency: v as CollectionServerSettings["digest_frequency"] })}>
            <SelectTrigger id={id} aria-describedby={hintId} className="w-full min-w-0 sm:w-72">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="off">Off</SelectItem>
              <SelectItem value="daily">Daily digest</SelectItem>
              <SelectItem value="weekly">Weekly digest</SelectItem>
            </SelectContent>
          </Select>
        )}
      </LabelledSelect>
      <div className="grid gap-4 sm:grid-cols-2">
        {SERVER_NUMBER_FIELDS.map((f) => (
          <FormField key={f.key} label={f.label} error={errors[f.key]} hint={f.hint}>
            {(control) => <NumberInput {...control} value={(s[f.key] as number) ?? null} onValueChange={(v) => set({ [f.key]: v })} suffix={f.suffix} />}
          </FormField>
        ))}
      </div>
      {md && (
        <fieldset className="grid min-w-0 gap-4 rounded-xl border p-4">
          <legend className="px-1 text-sm font-semibold">Monitoring defaults</legend>
          <div className="grid gap-4 sm:grid-cols-2">
            <ModeSelect label="Mode" value={md.mode} onChange={(v) => v && setMd({ mode: v })} modes={CHOOSABLE_MODES} />
            <AcquisitionSelect value={md.acquisition_mode} onChange={(v) => v && setMd({ acquisition_mode: v })} />
          </div>
          <div className="divide-y rounded-lg border px-3">
            <SwitchRow title="Alternative recordings" control={(c) => <Switch {...c} checked={md.alternatives} onCheckedChange={(v) => setMd({ alternatives: v })} />} />
            <SwitchRow title="Music videos" control={(c) => <Switch {...c} checked={md.videos} onCheckedChange={(v) => setMd({ videos: v })} />} />
            <SwitchRow title="Notify about new releases" control={(c) => <Switch {...c} checked={md.notify} onCheckedChange={(v) => setMd({ notify: v })} />} />
          </div>
          <CheckboxGroup legend="Release types" options={RELEASE_TYPE_OPTIONS} value={md.release_types} onChange={(v) => setMd({ release_types: v })} />
        </fieldset>
      )}
      <p className="text-[0.8rem] text-muted-foreground">Priority weights are kept as they are; they’re edited through the API.</p>
      <div className="flex justify-end">
        <Button type="submit" disabled={save.isPending || JSON.stringify(s) === JSON.stringify(initial)} data-testid="server-settings-save">
          {save.isPending ? "Saving…" : "Save server settings"}
        </Button>
      </div>
    </form>
  );
}

function ServerSettingsEditor() {
  const query = useQuery({ queryKey: monitoringKeys.serverSettings, queryFn: monitoringApi.serverSettings });
  if (query.isPending) return <Skeleton className="h-64" />;
  if (query.isError) return <ErrorState error={query.error} title="Couldn’t load the server settings" onRetry={() => void query.refetch()} />;
  return <ServerSettingsForm key={JSON.stringify(query.data)} initial={query.data} />;
}

/** `/collections/settings`: your preferences, and the server's limits (editable with acquisition.manage). */
export function CollectionSettingsPage() {
  const user = useCurrentUser();
  const canManage = hasPermission(user, "acquisition.manage");
  const prefs = useQuery({ queryKey: monitoringKeys.preferences, queryFn: monitoringApi.preferences });
  return (
    <div className="grid min-w-0 gap-5" data-testid="collection-settings-page">
      <SectionIntro title="Settings" description="Your notifications, defaults and automatic monitoring, and the limits this server sets for everyone." />
      {prefs.isPending ? (
        <Skeleton className="h-96" />
      ) : prefs.isError ? (
        <ErrorState error={prefs.error} title="Couldn’t load your preferences" onRetry={() => void prefs.refetch()} />
      ) : (
        <>
          <PreferencesForm key={JSON.stringify(prefs.data)} preferences={prefs.data} />
          <SettingsSection title="Server limits" description={canManage ? "What this server allows everyone. You can change them below." : "What this server allows everyone. Administrators who manage acquisition can change them."}>
            <ServerLimits preferences={prefs.data} />
          </SettingsSection>
        </>
      )}
      {canManage && (
        <SettingsSection title="Server settings" description="These apply to everyone on this server.">
          <ServerSettingsEditor />
        </SettingsSection>
      )}
    </div>
  );
}
