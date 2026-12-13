"use client";

/**
 * Sonara Time Machine (Phase 41), W1: Time Machine settings (`/time-machine/settings`). Your preferences
 * (`GET`/`PUT /timemachine/preferences`, every field with its range; they answer while Time Machine is off, so it can be
 * turned on again here): on or off (off keeps everything), automatic work, notifications (off until you turn them on)
 * with quiet hours in your time zone, On This Day's nearby days, the gap that splits sessions, seasons and weeks, which
 * file plays for a recording, the forgotten-favorites thresholds. "Count again" rebuilds the counts; Time Machine's jobs
 * are listed with cancel. Administrators also get the server's `timemachine` settings group (on for the server, jobs
 * at once, sharing), which works while Time Machine is off for the server.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Plus, RefreshCw, X } from "lucide-react";
import Link from "next/link";
import { type ReactNode, useId, useState } from "react";
import { toast } from "sonner";
import { PeriodPicker } from "@/components/timemachine/shared/period-picker";
import { Button } from "@/components/ui/button";
import { NumberInput, SelectField } from "@/components/ui/fields";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { ErrorState, ListSkeleton } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { disabledReason, retryUnlessDisabled, timeMachineApi, timeMachineKeys } from "@/lib/timemachine/api";
import { countLabel, formatInstantDay, JOB_KIND_LABELS, jobProgressText } from "@/lib/timemachine/format";
import { changedPreferences, ERA_WINDOWS, hourText, MAX_CONCURRENT_JOBS, PREFERENCE_RANGES, serverSettingsApi, serverSettingsKey, SUBSTITUTION_MODES, type TimeMachineServerSettings, UNAVAILABLE_CHOICES, validatePreferences } from "@/lib/timemachine/settings";
import type { JobSnapshot, TimeMachineJob, TimeMachinePreferences } from "@/lib/timemachine/types";
import { useTimeZone } from "../sessions/sessions-page";

const HOURS = Array.from({ length: 24 }, (_, h) => ({ value: String(h), label: hourText(h) }));
const WINDOWS = [{ value: "0", label: "The date only" }, ...Array.from({ length: 7 }, (_, i) => ({ value: String(i + 1), label: `${countLabel(i + 1, "day")} either side` }))];

function Group({ title, description, children, testId }: { title: string; description?: ReactNode; children: ReactNode; testId?: string }) {
  const id = useId();
  return (
    <section aria-labelledby={id} className="grid min-w-0 gap-3 rounded-2xl border border-border/70 bg-muted/20 p-4 sm:p-5" data-testid={testId}>
      <div className="grid gap-0.5">
        <h3 id={id} className="text-base font-semibold tracking-tight">
          {title}
        </h3>
        {description && <p className="text-sm text-muted-foreground">{description}</p>}
      </div>
      {children}
    </section>
  );
}

function Toggle({ title, description, checked, onChange, testId, disabled }: { title: string; description: ReactNode; checked: boolean; onChange: (v: boolean) => void; testId?: string; disabled?: boolean }) {
  return <SwitchRow className="py-1" title={title} description={description} disabled={disabled} control={(props) => <Switch {...props} checked={checked} onCheckedChange={onChange} disabled={disabled} data-testid={testId} />} />;
}

function Num({ label, value, onChange, range, error, suffix, testId }: { label: string; value: number; onChange: (v: number) => void; range: readonly [number, number]; error?: string; suffix?: string; testId?: string }) {
  return (
    <FormField label={label} error={error} hint={`${range[0].toLocaleString("en-US")}–${range[1].toLocaleString("en-US")}`}>
      {(control) => <NumberInput {...control} value={value} onValueChange={onChange} suffix={suffix} data-testid={testId} />}
    </FormField>
  );
}

function PreferencesForm({ saved, tz }: { saved: TimeMachinePreferences; tz: string }) {
  const queryClient = useQueryClient();
  const [draft, setDraft] = useState(saved);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [base, setBase] = useState(saved);
  if (saved !== base) {
    // Saved elsewhere (another tab, Time Machine turned on from a page): start from it.
    setBase(saved);
    setDraft(saved);
  }
  const set = <K extends keyof TimeMachinePreferences>(key: K, value: TimeMachinePreferences[K]) => setDraft((d) => ({ ...d, [key]: value }));
  const setQuiet = (changes: Partial<TimeMachinePreferences["quiet_hours"]>) => setDraft((d) => ({ ...d, quiet_hours: { ...d.quiet_hours, ...changes } }));
  const setForgotten = (changes: Partial<TimeMachinePreferences["forgotten"]>) => setDraft((d) => ({ ...d, forgotten: { ...d.forgotten, ...changes } }));
  const changes = changedPreferences(saved, draft);
  const dirty = Object.keys(changes).length > 0;
  const save = useMutation({
    mutationFn: () => timeMachineApi.savePreferences(changes),
    onSuccess: (next) => {
      queryClient.setQueryData(timeMachineKeys.preferences, next);
      // on/off and most preferences change what every page reads
      void queryClient.invalidateQueries({ queryKey: timeMachineKeys.all });
      void queryClient.invalidateQueries({ queryKey: ["me", "library"] });
      toast.success("Time Machine settings saved");
    },
    onError: (e) => {
      if (isApiError(e) && Object.keys(e.fieldErrors).length) setErrors(e.fieldErrors);
      toast.error(errorMessage(e, "Couldn’t save the settings."));
    },
  });
  const periods = draft.forgotten.periods;

  return (
    <form
      className="grid gap-4"
      noValidate
      data-testid="tm-preferences"
      onSubmit={(e) => {
        e.preventDefault();
        const found = validatePreferences(draft);
        setErrors(found);
        if (Object.keys(found).length === 0 && dirty) save.mutate();
      }}
    >
      <Group title="Time Machine" description="Nothing is deleted when you turn it off: your listening history and everything you made stay, and Time Machine picks up where it left off when you turn it on again.">
        <Toggle title="Use Time Machine" description={draft.enabled ? "On: the center, its sidebar destination and its daily work." : "Off: Time Machine is hidden and does no work for you."} checked={draft.enabled} onChange={(v) => set("enabled", v)} testId="tm-pref-enabled" />
        <Toggle title="Do things on its own" description="Today’s On This Day, daily memories and keeping dynamic playlists up to date. Off: only what you open or make." checked={draft.automated} onChange={(v) => set("automated", v)} testId="tm-pref-automated" />
      </Group>

      <Group title="Notifications" description={`Off unless you turn them on. Times are in your time zone (${tz}).`}>
        <Toggle title="Send Time Machine notifications" description="Memories of the day, anniversaries and reminders you set." checked={draft.notifications} onChange={(v) => set("notifications", v)} testId="tm-pref-notifications" />
        <div className="grid gap-3 sm:grid-cols-3">
          <FormField label="Daily memories at" error={errors.notify_hour}>
            {(control) => <SelectField {...control} value={String(draft.notify_hour)} onValueChange={(v) => set("notify_hour", Number(v))} options={HOURS} disabled={!draft.notifications} />}
          </FormField>
        </div>
        <Toggle title="Quiet hours" description="Notifications due inside them wait until they end." checked={draft.quiet_hours.enabled} onChange={(v) => setQuiet({ enabled: v })} disabled={!draft.notifications} testId="tm-pref-quiet" />
        {draft.quiet_hours.enabled && (
          <div className="grid gap-3 sm:grid-cols-3">
            <FormField label="From" error={errors["quiet_hours.start"]}>
              {(control) => <Input {...control} type="time" value={draft.quiet_hours.start} onChange={(e) => setQuiet({ start: e.target.value })} disabled={!draft.notifications} />}
            </FormField>
            <FormField label="Until" error={errors["quiet_hours.end"]} hint="Past midnight is fine; the same time means no quiet hours.">
              {(control) => <Input {...control} type="time" value={draft.quiet_hours.end} onChange={(e) => setQuiet({ end: e.target.value })} disabled={!draft.notifications} />}
            </FormField>
          </div>
        )}
      </Group>

      <Group title="On This Day and sessions">
        <div className="grid gap-3 sm:grid-cols-2">
          <FormField label="Nearby days" error={errors.on_this_day_window} hint="Plays this close to the date show apart from the date itself.">
            {(control) => <SelectField {...control} value={String(draft.on_this_day_window)} onValueChange={(v) => set("on_this_day_window", Number(v))} options={WINDOWS} />}
          </FormField>
          <Num label="A new session starts after" value={draft.session_gap_min} onChange={(v) => set("session_gap_min", v)} range={PREFERENCE_RANGES.session_gap_min} error={errors.session_gap_min} suffix="min" testId="tm-pref-gap" />
        </div>
      </Group>

      <Group title="Seasons, weeks and eras">
        <div className="grid gap-3 sm:grid-cols-3">
          <FormField label="Seasons follow" hint="Which months are summer">
            {(control) => (
              <SelectField
                {...control}
                value={draft.hemisphere}
                onValueChange={(v) => set("hemisphere", v)}
                options={[
                  { value: "north", label: "The northern hemisphere" },
                  { value: "south", label: "The southern hemisphere" },
                ]}
              />
            )}
          </FormField>
          <FormField label="Weeks start on" hint="Calendars only; weeks in periods are ISO weeks">
            {(control) => (
              <SelectField
                {...control}
                value={draft.week_starts}
                onValueChange={(v) => set("week_starts", v)}
                options={[
                  { value: "monday", label: "Monday" },
                  { value: "sunday", label: "Sunday" },
                ]}
              />
            )}
          </FormField>
          <FormField label="Listening eras are found in" hint="The windows era analysis compares">
            {(control) => <SelectField {...control} value={draft.era_window} onValueChange={(v) => set("era_window", v)} options={ERA_WINDOWS} />}
          </FormField>
        </div>
      </Group>

      <Group title="Playing recordings from back then" description="A recording you played may now be another file, or not in your library at all.">
        <fieldset className="grid gap-2">
          <legend className="mb-1 text-sm font-medium">Which file plays</legend>
          {SUBSTITUTION_MODES.map((m) => {
            const id = `tm-sub-${m.value}`;
            return (
              <label key={m.value} htmlFor={id} className="flex cursor-pointer items-start gap-2 rounded-lg p-1.5 has-[:focus-visible]:ring-2 has-[:focus-visible]:ring-ring">
                <input id={id} type="radio" name="tm-substitution" checked={draft.substitution.mode === m.value} onChange={() => set("substitution", { ...draft.substitution, mode: m.value })} className="mt-1 size-4 accent-[var(--foreground)]" />
                <span className="grid gap-0.5">
                  <span className="text-sm">{m.label}</span>
                  <span className="text-xs text-muted-foreground">{m.description}</span>
                </span>
              </label>
            );
          })}
        </fieldset>
        <FormField label="Recordings that can’t be played now" className="max-w-sm">
          {(control) => <SelectField {...control} value={draft.substitution.unavailable} onValueChange={(v) => set("substitution", { ...draft.substitution, unavailable: v })} options={UNAVAILABLE_CHOICES} />}
        </FormField>
      </Group>

      <Group title="Forgotten favorites" description="What counts as a favorite you’ve forgotten.">
        <div className="grid gap-3 sm:grid-cols-3">
          <Num label="Played at least" value={draft.forgotten.min_plays} onChange={(v) => setForgotten({ min_plays: v })} range={PREFERENCE_RANGES.min_plays} error={errors["forgotten.min_plays"]} suffix="times" />
          <Num label="Not played for at least" value={draft.forgotten.min_days_since} onChange={(v) => setForgotten({ min_days_since: v })} range={PREFERENCE_RANGES.min_days_since} error={errors["forgotten.min_days_since"]} suffix="days" />
          <Num label="Recent plays allowed" value={draft.forgotten.max_recent_plays} onChange={(v) => setForgotten({ max_recent_plays: v })} range={PREFERENCE_RANGES.max_recent_plays} error={errors["forgotten.max_recent_plays"]} />
          <Num label="“Recent” means the last" value={draft.forgotten.recent_days} onChange={(v) => setForgotten({ recent_days: v })} range={PREFERENCE_RANGES.recent_days} error={errors["forgotten.recent_days"]} suffix="days" />
          <Num label="Artist affinity at least" value={draft.forgotten.min_affinity} onChange={(v) => setForgotten({ min_affinity: v })} range={PREFERENCE_RANGES.min_affinity} error={errors["forgotten.min_affinity"]} />
        </div>
        <p className="text-xs text-muted-foreground">Artist affinity compares a recording’s most played artist with your most played one: 0 lets any artist in, 1 only your most played artist.</p>
        <fieldset className="grid gap-2">
          <legend className="text-sm font-medium">Only from these periods</legend>
          {periods.length === 0 && <p className="text-sm text-muted-foreground">Any time in your history.</p>}
          {periods.map((spec, i) => (
            <div key={`${i}-${periods.length}`} className="flex flex-wrap items-start gap-2 rounded-xl border border-border/70 p-3">
              <PeriodPicker value={spec} onChange={(next) => setForgotten({ periods: periods.map((p, j) => (j === i ? next : p)) })} label={`Period ${i + 1}`} className="min-w-0 flex-1" showResolved={false} />
              <Button type="button" variant="ghost" size="sm" onClick={() => setForgotten({ periods: periods.filter((_, j) => j !== i) })} aria-label={`Remove period ${i + 1}`}>
                <X aria-hidden /> Remove
              </Button>
            </div>
          ))}
          {errors["forgotten.periods"] && <p className="text-sm text-destructive">{errors["forgotten.periods"]}</p>}
          {periods.length < PREFERENCE_RANGES.forgotten_periods[1] && (
            <div>
              <Button type="button" variant="outline" size="sm" onClick={() => setForgotten({ periods: [...periods, `year:${new Date().getFullYear() - 1}`] })}>
                <Plus aria-hidden /> Add a period
              </Button>
            </div>
          )}
        </fieldset>
      </Group>

      <div className="sticky bottom-2 z-10 flex flex-wrap items-center gap-3 rounded-xl border bg-background/95 p-3 shadow-sm">
        <Button type="submit" disabled={!dirty || save.isPending} data-testid="tm-pref-save">
          {save.isPending ? "Saving…" : "Save settings"}
        </Button>
        {dirty && (
          <Button
            type="button"
            variant="ghost"
            onClick={() => {
              setDraft(saved);
              setErrors({});
            }}
          >
            Undo changes
          </Button>
        )}
        {Object.keys(errors).length > 0 && (
          <p className="text-sm text-destructive" role="alert">
            Some settings need another look.
          </p>
        )}
      </div>
    </form>
  );
}

function JobRow({ job }: { job: TimeMachineJob }) {
  const queryClient = useQueryClient();
  const active = job.status === "queued" || job.status === "running" || job.status === "waiting";
  const cancel = useMutation({
    mutationFn: () => timeMachineApi.cancelJob(job.id),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: timeMachineKeys.jobs });
      toast.success("Stopping");
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t stop it.")),
  });
  const kind = JOB_KIND_LABELS[job.kind] ?? job.kind;
  return (
    <li className="flex flex-wrap items-center justify-between gap-2 px-3 py-2 text-sm" data-testid="tm-job">
      <div className="grid gap-0.5">
        <span className="font-medium">{kind}</span>
        <span className="text-xs text-muted-foreground">
          {jobProgressText(job as unknown as JobSnapshot)} · {formatInstantDay(job.created_at)}
          {job.error && ` · ${job.error}`}
        </span>
      </div>
      {active && (
        <Button variant="ghost" size="sm" onClick={() => cancel.mutate()} disabled={cancel.isPending || job.cancel_requested} aria-label={`Stop ${kind.toLowerCase()}`}>
          {job.cancel_requested ? "Stopping…" : "Stop"}
        </Button>
      )}
    </li>
  );
}

function Work() {
  const queryClient = useQueryClient();
  const jobs = useQuery({ queryKey: [...timeMachineKeys.jobs, "recent"], queryFn: () => timeMachineApi.jobs({ limit: 20 }), retry: retryUnlessDisabled });
  const rebuild = useMutation({
    mutationFn: () => timeMachineApi.rebuild(),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: timeMachineKeys.jobs });
      void queryClient.invalidateQueries({ queryKey: timeMachineKeys.overview });
      toast.success("Time Machine is counting your listening history again");
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t start counting again.")),
  });
  if (jobs.isError && disabledReason(jobs.error)) return null;
  const items = jobs.data?.items ?? [];
  return (
    <Group title="Counting and other work" description="Time Machine counts your listening history as it grows. Count again if numbers look wrong after a large import or a change of time zone; everything keeps working meanwhile." testId="tm-work">
      <div>
        <Button variant="outline" onClick={() => rebuild.mutate()} disabled={rebuild.isPending} data-testid="tm-count-again">
          <RefreshCw aria-hidden /> Count again
        </Button>
      </div>
      {jobs.isPending && <ListSkeleton rows={2} />}
      {jobs.isError && <ErrorState error={jobs.error} title="Couldn’t load Time Machine’s work" onRetry={() => void jobs.refetch()} />}
      {jobs.isSuccess && items.length === 0 && <p className="text-sm text-muted-foreground">No work yet.</p>}
      {items.length > 0 && (
        <ul className="divide-y rounded-xl border" aria-label="Recent work">
          {items.map((j) => (
            <JobRow key={j.id} job={j} />
          ))}
        </ul>
      )}
    </Group>
  );
}

function ServerSettings() {
  const queryClient = useQueryClient();
  const query = useQuery({ queryKey: serverSettingsKey, queryFn: serverSettingsApi.get });
  const [draft, setDraft] = useState<TimeMachineServerSettings | null>(null);
  const [error, setError] = useState<string | null>(null);
  const save = useMutation({
    mutationFn: (value: TimeMachineServerSettings) => serverSettingsApi.save(value),
    onSuccess: (next) => {
      queryClient.setQueryData(serverSettingsKey, next);
      setDraft(null);
      void queryClient.invalidateQueries({ queryKey: timeMachineKeys.all });
      void queryClient.invalidateQueries({ queryKey: ["me", "library"] });
      toast.success("Server settings saved");
    },
    onError: (e) => setError(isApiError(e) ? (Object.values(e.fieldErrors)[0] ?? e.message) : errorMessage(e, "Couldn’t save the server settings.")),
  });
  if (query.isPending) return <ListSkeleton rows={2} />;
  if (query.isError) return <ErrorState error={query.error} title="Couldn’t load the server’s Time Machine settings" onRetry={() => void query.refetch()} />;
  const value = draft ?? query.data;
  const dirty = draft !== null && JSON.stringify(draft) !== JSON.stringify(query.data);
  const [lo, hi] = MAX_CONCURRENT_JOBS;
  return (
    <Group title="This server" description="For everyone on this server. Turning Time Machine off hides it for everyone and stops its work; nobody’s data is deleted." testId="tm-server-settings">
      <form
        className="grid gap-2"
        noValidate
        onSubmit={(e) => {
          e.preventDefault();
          if (!Number.isInteger(value.max_concurrent_jobs) || value.max_concurrent_jobs < lo || value.max_concurrent_jobs > hi) return setError(`Enter a whole number from ${lo} to ${hi}.`);
          setError(null);
          save.mutate(value);
        }}
      >
        <Toggle title="Time Machine on this server" description={value.enabled ? "On for everyone with library.stream." : "Off for everyone."} checked={value.enabled} onChange={(v) => setDraft({ ...value, enabled: v })} testId="tm-server-enabled" />
        <Toggle title="Sharing" description="People may share Time Machine snapshots with people or roles on this server. There are never public links." checked={value.allow_sharing} onChange={(v) => setDraft({ ...value, allow_sharing: v })} />
        <FormField label="Time Machine jobs at once" className="max-w-56" error={error} hint={`${lo}–${hi}. Counting, analyses and large soundtracks.`}>
          {(control) => <NumberInput {...control} value={value.max_concurrent_jobs} onValueChange={(v) => setDraft({ ...value, max_concurrent_jobs: v })} />}
        </FormField>
        <div className="flex gap-2 pt-1">
          <Button type="submit" variant="outline" disabled={!dirty || save.isPending} data-testid="tm-server-save">
            {save.isPending ? "Saving…" : "Save server settings"}
          </Button>
        </div>
      </form>
    </Group>
  );
}

export function TimeMachineSettingsPage() {
  const user = useCurrentUser();
  const tz = useTimeZone();
  const prefs = useQuery({ queryKey: timeMachineKeys.preferences, queryFn: timeMachineApi.preferences, retry: retryUnlessDisabled });
  const admin = hasPermission(user, "system.manage");
  return (
    <div className="grid min-w-0 gap-5" data-testid="tm-settings">
      <div className="grid gap-1">
        <h2 className="text-lg font-semibold tracking-tight">Settings</h2>
        <p className="text-sm text-muted-foreground">
          How Time Machine works for you. What it stores, what you keep out of it and deleting it are in{" "}
          <Link href="/settings/privacy" className="font-medium text-foreground underline-offset-4 hover:underline focus-visible:underline">
            Privacy settings
          </Link>
          .
        </p>
      </div>
      {prefs.isPending && <ListSkeleton rows={6} />}
      {prefs.isError && <ErrorState error={prefs.error} title="Couldn’t load your Time Machine settings" onRetry={() => void prefs.refetch()} />}
      {prefs.data && (
        <>
          {!prefs.data.enabled && (
            <p className="text-sm">
              <ToneBadge tone="neutral">Off</ToneBadge> <span className="text-muted-foreground">You turned Time Machine off. Turn it on below; everything was kept.</span>
            </p>
          )}
          <PreferencesForm saved={prefs.data} tz={tz} />
          {prefs.data.enabled && <Work />}
        </>
      )}
      {admin && <ServerSettings />}
    </div>
  );
}
