"use client";

/**
 * Sonara Watch (Phase 37), WN: how Watch notifications reach the person (§53.11, §53.35): instantly or as one daily
 * or weekly summary (`/watch/digest`), which kinds notify them, their reminder offsets and quiet hours, how the release
 * calendar opens (`/watch/preferences`), and, for administrators, the server's defaults (`/settings/watch`, read
 * again and merged on every save: `PUT` replaces the whole group).
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { type ReactNode, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { ErrorState, ListSkeleton } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { errorMessage } from "@/lib/api/errors";
import { watchKeys, watchPreferencesApi } from "@/lib/watch/api";
import { DIGEST_LABELS, type DigestFrequency, NOTIFY_EVENT_LABELS, notifyApi, notifyKeys, offsetText, parseOffsets, validClock, type WatchServerNotifySettings } from "@/lib/watch/notify";
import { NOTIFY_EVENTS, type WatchCalendarPreferences, type WatchPreferences } from "@/lib/watch/types";

function Group({ title, description, children, testId }: { title: string; description?: string; children: ReactNode; testId?: string }) {
  return (
    <fieldset className="grid gap-3 rounded-2xl border p-4" data-testid={testId}>
      <legend className="px-1 text-sm font-semibold">{title}</legend>
      {description && <p className="-mt-1 text-sm text-muted-foreground">{description}</p>}
      {children}
    </fieldset>
  );
}

function DigestChoice() {
  const queryClient = useQueryClient();
  const digest = useQuery({ queryKey: notifyKeys.digest, queryFn: notifyApi.digest, retry: false });
  const save = useMutation({
    mutationFn: (frequency: DigestFrequency | null) => notifyApi.setDigest(frequency),
    onSuccess: (data) => {
      queryClient.setQueryData(notifyKeys.digest, data);
      toast.success(`Watch notifications: ${DIGEST_LABELS[data.frequency].toLowerCase()}.`);
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t save how you get Watch notifications.")),
  });
  if (digest.isPending) return <ListSkeleton rows={1} />;
  if (digest.isError) return <ErrorState error={digest.error} title="Couldn’t load your notification summary choice" onRetry={() => void digest.refetch()} />;
  const d = digest.data;
  const value = d.chosen ?? "default";
  const options = [
    { value: "default", label: `The server’s default (${DIGEST_LABELS[d.server_default].toLowerCase()})` },
    ...(["instant", "daily", "weekly"] as const).map((f) => ({ value: f, label: DIGEST_LABELS[f] })),
  ];
  return (
    <div className="grid gap-2" data-testid="watch-digest">
      {d.available ? (
        <FormField label="Get Watch notifications" hint="A summary counts each release once per kind of news; monitoring problems always arrive at once.">
          {(control) => (
            <SelectField {...control} value={value} onValueChange={(v) => save.mutate(v === "default" ? null : (v as DigestFrequency))} options={options} disabled={save.isPending} />
          )}
        </FormField>
      ) : (
        <p className="text-sm text-muted-foreground">This server sends Watch notifications as they happen (summaries are turned off).</p>
      )}
      {d.muted && <p className="text-sm text-muted-foreground">You turned Watch notifications off in your notification settings: nothing arrives until you turn them back on.</p>}
    </div>
  );
}

function EventChoices({ prefs, onSave, saving }: { prefs: WatchPreferences; onSave: (changes: Partial<WatchPreferences>) => void; saving: boolean }) {
  return (
    <ul className="grid gap-3 sm:grid-cols-2" data-testid="watch-events">
      {NOTIFY_EVENTS.map((event) => {
        const on = prefs.events[event] !== false;
        const id = `watch-event-${event}`;
        return (
          <li key={event} className="flex items-start gap-3">
            <Checkbox id={id} checked={on} disabled={saving} onCheckedChange={(checked) => onSave({ events: { ...prefs.events, [event]: checked === true } })} aria-describedby={`${id}-hint`} />
            <div className="grid gap-0.5">
              <Label htmlFor={id}>{NOTIFY_EVENT_LABELS[event].label}</Label>
              <p id={`${id}-hint`} className="text-xs text-muted-foreground">
                {NOTIFY_EVENT_LABELS[event].description}
              </p>
            </div>
          </li>
        );
      })}
    </ul>
  );
}

function ReminderChoices({ prefs, onSave, saving }: { prefs: WatchPreferences; onSave: (changes: Partial<WatchPreferences>) => void; saving: boolean }) {
  const [text, setText] = useState(prefs.reminder_offsets ? prefs.reminder_offsets.join(", ") : "");
  const parsed = text.trim() === "" ? null : parseOffsets(text);
  const invalid = text.trim() !== "" && parsed === null;
  return (
    <div className="grid gap-3">
      <div className="flex items-center gap-2">
        <Switch id="watch-reminders" checked={prefs.reminders} disabled={saving} onCheckedChange={(on) => onSave({ reminders: on })} />
        <Label htmlFor="watch-reminders">Remind me of upcoming releases of artists I follow or monitor</Label>
      </div>
      <form
        className="grid gap-2 sm:max-w-md"
        onSubmit={(event) => {
          event.preventDefault();
          if (!invalid) onSave({ reminder_offsets: parsed });
        }}
      >
        <FormField
          label="When"
          error={invalid ? "Up to five whole numbers of days before, 0–365, like 7, 1, 0" : null}
          hint={parsed ? parsed.map(offsetText).join(", ") : "Empty: the server’s defaults. 0 is the release day; a date known only to the month or year waits for the day."}
        >
          {(control) => <Input {...control} value={text} onChange={(e) => setText(e.target.value)} placeholder="7, 1, 0" inputMode="numeric" disabled={!prefs.reminders} />}
        </FormField>
        <Button type="submit" variant="outline" className="justify-self-start" disabled={saving || invalid || !prefs.reminders}>
          Save reminder days
        </Button>
      </form>
    </div>
  );
}

function QuietHours({ prefs, onSave, saving }: { prefs: WatchPreferences; onSave: (changes: Partial<WatchPreferences>) => void; saving: boolean }) {
  const [start, setStart] = useState(prefs.quiet_hours.start);
  const [end, setEnd] = useState(prefs.quiet_hours.end);
  const bad = !validClock(start) || !validClock(end);
  return (
    <div className="grid gap-3" data-testid="watch-quiet-hours">
      <div className="flex items-center gap-2">
        <Switch id="watch-quiet" checked={prefs.quiet_hours.enabled} disabled={saving || bad} onCheckedChange={(on) => onSave({ quiet_hours: { enabled: on, start, end } })} />
        <Label htmlFor="watch-quiet">Quiet hours</Label>
      </div>
      <form
        className="flex flex-wrap items-end gap-3"
        onSubmit={(event) => {
          event.preventDefault();
          if (!bad) onSave({ quiet_hours: { enabled: prefs.quiet_hours.enabled, start, end } });
        }}
      >
        <FormField label="From">{(control) => <Input {...control} type="time" value={start} onChange={(e) => setStart(e.target.value)} className="w-32" />}</FormField>
        <FormField label="Until">{(control) => <Input {...control} type="time" value={end} onChange={(e) => setEnd(e.target.value)} className="w-32" />}</FormField>
        <Button type="submit" variant="outline" disabled={saving || bad}>
          Save quiet hours
        </Button>
      </form>
      <p className="text-xs text-muted-foreground">In your time zone. Notifications still appear in Sonara; webhooks and notification modules get them when the quiet hours end. Administrator alerts never wait.</p>
    </div>
  );
}

const CALENDAR_VIEWS: { value: WatchCalendarPreferences["view"]; label: string }[] = [
  { value: "month", label: "Month" },
  { value: "week", label: "Week" },
  { value: "agenda", label: "Agenda" },
  { value: "timeline", label: "Timeline" },
];

/** How the release calendar opens (`calendar`; the server replaces the object whole, so all of it is sent). */
function CalendarDefaults({ prefs, onSave, saving }: { prefs: WatchPreferences; onSave: (changes: Partial<WatchPreferences>) => void; saving: boolean }) {
  const c = prefs.calendar;
  const set = (patch: Partial<WatchCalendarPreferences>) => onSave({ calendar: { ...c, ...patch } });
  const toggle = (id: string, key: "show_provisional" | "include_videos" | "followed_only", label: string) => (
    <div className="flex items-center gap-2">
      <Switch id={id} checked={c[key]} disabled={saving} onCheckedChange={(on) => set({ [key]: on })} />
      <Label htmlFor={id}>{label}</Label>
    </div>
  );
  return (
    <div className="grid gap-3" data-testid="watch-calendar-defaults">
      <div className="grid gap-3 sm:max-w-md sm:grid-cols-2">
        <FormField label="Opens in">
          {(control) => <SelectField {...control} value={c.view} onValueChange={(v) => set({ view: v as WatchCalendarPreferences["view"] })} disabled={saving} options={CALENDAR_VIEWS} />}
        </FormField>
        <FormField label="Weeks start on">
          {(control) => (
            <SelectField
              {...control}
              value={c.week_starts}
              onValueChange={(v) => set({ week_starts: v as WatchCalendarPreferences["week_starts"] })}
              disabled={saving}
              options={[
                { value: "monday", label: "Monday" },
                { value: "sunday", label: "Sunday" },
              ]}
            />
          )}
        </FormField>
      </div>
      {toggle("watch-calendar-provisional", "show_provisional", "Show dates known only to the month or year")}
      {toggle("watch-calendar-videos", "include_videos", "Show music videos on the day they were found")}
      {toggle("watch-calendar-followed", "followed_only", "Only artists I follow")}
      <p className="text-xs text-muted-foreground">The calendar opens with these; changing a view or filter there lasts until you leave the page.</p>
    </div>
  );
}

/** The person's own choices: the summary, the kinds, reminders, quiet hours and the calendar's defaults. */
export function NotificationSettings() {
  const queryClient = useQueryClient();
  const prefs = useQuery({ queryKey: watchKeys.preferences, queryFn: watchPreferencesApi.get, retry: false });
  const save = useMutation({
    mutationFn: (changes: Partial<WatchPreferences>) => watchPreferencesApi.update(changes),
    onSuccess: (data) => {
      queryClient.setQueryData(watchKeys.preferences, data);
      void queryClient.invalidateQueries({ queryKey: watchKeys.reminders });
      toast.success("Saved.");
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t save your notification choices.")),
  });
  return (
    <div className="grid gap-4" data-testid="watch-notification-settings">
      <Group title="Summaries" description="Get Watch news as it happens, or as one summary a day or a week.">
        <DigestChoice />
      </Group>
      {prefs.isPending ? (
        <ListSkeleton rows={3} />
      ) : prefs.isError ? (
        <ErrorState error={prefs.error} title="Couldn’t load your Watch preferences" onRetry={() => void prefs.refetch()} />
      ) : (
        <>
          <Group title="What notifies you" description="Each artist’s notifications can also be turned off on its page.">
            <EventChoices prefs={prefs.data} onSave={(c) => save.mutate(c)} saving={save.isPending} />
          </Group>
          <Group title="Reminders" testId="watch-reminder-settings">
            <ReminderChoices key={String(prefs.data.reminder_offsets)} prefs={prefs.data} onSave={(c) => save.mutate(c)} saving={save.isPending} />
          </Group>
          <Group title="Quiet hours">
            <QuietHours key={`${prefs.data.quiet_hours.start}-${prefs.data.quiet_hours.end}`} prefs={prefs.data} onSave={(c) => save.mutate(c)} saving={save.isPending} />
          </Group>
          <Group title="Release calendar" description="How the release calendar opens.">
            <CalendarDefaults prefs={prefs.data} onSave={(c) => save.mutate(c)} saving={save.isPending} />
          </Group>
        </>
      )}
      <p className="text-sm text-muted-foreground">Email and push notifications are available through a notification module (Settings → Modules); Sonara sends Watch notifications in the app, to your webhooks and to those modules.</p>
    </div>
  );
}

/** Administrators: the server's defaults for reminders, summaries and calendar feeds (`/settings/watch`). */
export function ServerNotifySettings() {
  const queryClient = useQueryClient();
  const server = useQuery({ queryKey: notifyKeys.server, queryFn: notifyApi.serverSettings, retry: false });
  const [offsets, setOffsets] = useState<string | null>(null);
  const [cap, setCap] = useState<string | null>(null);
  const save = useMutation({
    mutationFn: (changes: Partial<WatchServerNotifySettings>) => notifyApi.saveServerSettings(changes),
    onSuccess: (data) => {
      queryClient.setQueryData(notifyKeys.server, data);
      void queryClient.invalidateQueries({ queryKey: notifyKeys.digest });
      setOffsets(null);
      setCap(null);
      toast.success("Server defaults saved.");
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t save the server’s Watch settings.")),
  });
  if (server.isPending) return <ListSkeleton rows={2} />;
  if (server.isError) return <ErrorState error={server.error} title="Couldn’t load the server’s Watch settings" onRetry={() => void server.refetch()} />;
  const s = server.data;
  const daysText = offsets ?? s.reminder_offsets_days.join(", ");
  const parsed = parseOffsets(daysText);
  const capText = cap ?? String(s.max_calendar_feeds_per_user);
  const capValue = /^\d{1,3}$/.test(capText) && Number(capText) <= 100 ? Number(capText) : null;
  return (
    <Group title="Server defaults" description="For everyone on this server who didn’t choose otherwise." testId="watch-server-notify">
      <FormField label="Watch notifications by default">
        {(control) => (
          <SelectField
            {...control}
            value={s.digest_frequency}
            onValueChange={(v) => save.mutate({ digest_frequency: v as WatchServerNotifySettings["digest_frequency"] })}
            disabled={save.isPending}
            options={[
              { value: "off", label: "As they happen (no summaries)" },
              { value: "daily", label: "One daily summary" },
              { value: "weekly", label: "One weekly summary" },
            ]}
          />
        )}
      </FormField>
      <form
        className="grid gap-2 sm:max-w-md"
        onSubmit={(event) => {
          event.preventDefault();
          if (parsed) save.mutate({ reminder_offsets_days: parsed });
        }}
      >
        <FormField label="Reminder days" error={parsed ? null : "Up to five whole numbers of days before, 0–365"} hint={parsed ? parsed.map(offsetText).join(", ") : undefined}>
          {(control) => <Input {...control} value={daysText} onChange={(e) => setOffsets(e.target.value)} inputMode="numeric" />}
        </FormField>
        <Button type="submit" variant="outline" className="justify-self-start" disabled={save.isPending || !parsed}>
          Save reminder days
        </Button>
      </form>
      <div className="flex items-center gap-2">
        <Switch id="watch-feeds-enabled" checked={s.calendar_feeds_enabled} disabled={save.isPending} onCheckedChange={(on) => save.mutate({ calendar_feeds_enabled: on })} />
        <Label htmlFor="watch-feeds-enabled">Allow private calendar feeds (turning them off stops existing ones too)</Label>
      </div>
      <form
        className="flex flex-wrap items-end gap-3"
        onSubmit={(event) => {
          event.preventDefault();
          if (capValue !== null) save.mutate({ max_calendar_feeds_per_user: capValue });
        }}
      >
        <FormField label="Calendar feeds per person" error={capValue === null ? "A whole number, 0–100" : null}>
          {(control) => <Input {...control} value={capText} onChange={(e) => setCap(e.target.value)} inputMode="numeric" className="w-24" />}
        </FormField>
        <Button type="submit" variant="outline" disabled={save.isPending || capValue === null}>
          Save
        </Button>
      </form>
    </Group>
  );
}
