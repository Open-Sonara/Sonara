"use client";

/**
 * Sonara Insights (Phase 43): the center's settings (`/insights/settings`). Your preferences (`GET/PUT
 * /insights/preferences`) and, for administrators, the server's `insights` settings group. Both work while Insights is off,
 * so it can be turned on here. What belongs to a page that isn't built is left out (`lib/insights/settings.ts`).
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { type ReactNode, useId, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { NumberInput, SelectField } from "@/components/ui/fields";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { useHashScroll } from "@/components/settings/service-keys";
import { insightsKeys } from "@/lib/insights/keys";
import { insightsPageBuilt } from "@/lib/insights/nav";
import {
  type InsightsServerSettings,
  type KeepSetting,
  offeredGroups,
  preferenceChanges,
  preferenceProblems,
  SESSION_GAP,
  type ServerGroup,
  serverProblems,
  type ServerSetting,
  serverSettingsApi,
  serverSettingsKey,
} from "@/lib/insights/settings";
import type { InsightsPreferences } from "@/lib/insights/types";
import { useInsightsPreferences, useSaveInsightsPreferences } from "@/lib/insights/use-insights";
import { DATA_QUALITY } from "@/lib/insights/w3/data";
import { type RetentionKey, shortened, takenBy } from "@/lib/insights/w5/deleting";
import { useInsightsOn } from "@/lib/insights/w5/use-choices";
import { ModulesSection } from "../extensions/extensions-page";
import { Note } from "../parts";
import { LimitsEffect, ShorterLimits, useLimitsPreview } from "../privacy/limits";

const same = (a: unknown, b: unknown) => JSON.stringify(a) === JSON.stringify(b);
const LINK = "rounded-sm font-medium underline underline-offset-4 outline-none focus-visible:ring-2 focus-visible:ring-ring";

const SHARING_LINKS = [
  { href: "/insights/shared?view=sharing", label: "What you share" },
  { href: "/insights/shared?view=profile", label: "Your public profile" },
  { href: "/insights/shared", label: "Cards" },
];

/** `anchor`: what links to this group (`/insights/settings#retention`). */
function Group({ title, description, children, testId, anchor }: { title: string; description?: ReactNode; children: ReactNode; testId?: string; anchor?: string }) {
  const id = useId();
  return (
    <section id={anchor} aria-labelledby={id} className="grid scroll-mt-20 min-w-0 gap-3 rounded-2xl border border-border/70 bg-muted/20 p-4 sm:p-5" data-testid={testId}>
      <div className="grid gap-0.5">
        <h3 id={id} className="text-base font-semibold tracking-tight">
          {title}
        </h3>
        {description && <div className="text-sm text-pretty text-muted-foreground">{description}</div>}
      </div>
      {children}
    </section>
  );
}

function Toggle({ title, description, checked, onChange, testId, disabled }: { title: string; description: ReactNode; checked: boolean; onChange: (v: boolean) => void; testId?: string; disabled?: boolean }) {
  return <SwitchRow className="py-1" title={title} description={description} disabled={disabled} control={(props) => <Switch {...props} checked={checked} onCheckedChange={onChange} disabled={disabled} data-testid={testId} />} />;
}

/** What turning Insights off stops, and what it leaves alone: it is only the pages that count, never what is counted. */
function OffMeans({ everyone }: { everyone?: boolean }) {
  const [my, me] = everyone ? ["people’s", "anybody"] : ["your", "you"];
  const parts = [
    {
      title: "Stops while it’s off",
      items: [
        "Insights’ pages. Statistics is in their place.",
        ...(insightsPageBuilt("shared") ? [`What ${me === "you" ? "you share" : "anybody shares"} from here: shares, links, public profiles and cards on websites open nothing.`] : []),
        ...(insightsPageBuilt("reports") ? ["Reports, exports and playlists that keep themselves up to date. They go on when it’s on again."] : []),
      ],
    },
    {
      title: "Goes on",
      items: [`Recording ${my} plays. Whether they’re recorded is a setting in Privacy.`, "Scrobbling, Statistics, Rewind, Time Machine and Blend.", "Nothing is deleted, so everything is there when it’s on again."],
    },
  ];
  return (
    <details className="text-sm">
      <summary className="w-fit cursor-pointer rounded-sm text-muted-foreground outline-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring">What turning it off does and doesn’t do</summary>
      <div className="grid gap-4 pt-3 sm:grid-cols-2">
        {parts.map((p) => (
          <div key={p.title} className="grid content-start gap-1">
            <p className="font-medium">{p.title}</p>
            <ul className="grid list-disc gap-1 pl-4 text-pretty text-muted-foreground">
              {p.items.map((i) => (
                <li key={i}>{i}</li>
              ))}
            </ul>
          </div>
        ))}
      </div>
    </details>
  );
}

function SaveRow({ dirty, pending, label, onUndo, testId }: { dirty: boolean; pending: boolean; label: string; onUndo: () => void; testId: string }) {
  return (
    <div className="flex flex-wrap items-center gap-2">
      <Button type="submit" disabled={!dirty || pending} data-testid={testId}>
        {pending ? "Saving…" : label}
      </Button>
      {dirty && (
        <Button type="button" variant="ghost" onClick={onUndo} disabled={pending}>
          Undo changes
        </Button>
      )}
    </div>
  );
}

/** A copy to edit. What is saved elsewhere replaces it only while it has no edits. */
function useDraft<T>(saved: T): [T, (next: T) => void] {
  const [draft, setDraft] = useState(saved);
  const [base, setBase] = useState(saved);
  if (base !== saved) {
    if (same(draft, base)) setDraft(saved);
    setBase(saved);
  }
  return [draft, setDraft];
}

// --- yours ---------------------------------------------------------------------------------------------------------------

function PreferencesForm({ saved }: { saved: InsightsPreferences }) {
  const [draft, setDraft] = useDraft(saved);
  const [tried, setTried] = useState(false);
  const [refused, setRefused] = useState<Record<string, string>>({});
  const save = useSaveInsightsPreferences();
  const set = (changes: Partial<InsightsPreferences>) => {
    setDraft({ ...draft, ...changes });
    setRefused({});
  };
  const problems = preferenceProblems(draft);
  const errors = { ...(tried ? problems : {}), ...refused };
  const changes = preferenceChanges(saved, draft);
  const dirty = Object.keys(changes).length > 0;
  const quiet = draft.quiet_hours;
  const notifies = (["reports", "exports", "achievements"] as const).some((k) => insightsPageBuilt(k));
  return (
    <form
      className="grid gap-4"
      noValidate
      data-testid="insights-preferences"
      onSubmit={(e) => {
        e.preventDefault();
        setTried(true);
        if (Object.keys(problems).length > 0 || !dirty) return;
        save.mutate(changes, {
          onSuccess: () => {
            setTried(false);
            toast.success(changes.enabled === false ? "Saved. Insights is off for you; Statistics is in its place." : "Saved.");
          },
          onError: (error) => {
            if (isApiError(error) && error.status === 422) setRefused(error.fieldErrors as Record<string, string>);
            toast.error(errorMessage(error, "Couldn’t save your preferences."));
          },
        });
      }}
    >
      <Group title="Insights">
        <Toggle
          title="Use Insights"
          description="Off: the pages are hidden for you and the Statistics page takes their place."
          checked={draft.enabled}
          onChange={(enabled) => set({ enabled })}
          testId="insights-pref-enabled"
        />
        <OffMeans />
        <FormField label="Pages open with" className="max-w-xs">
          {(c) => <SelectField {...c} value={draft.default_period} onValueChange={(default_period) => set({ default_period })} options={draft.default_periods.map((p) => ({ value: p.id, label: p.label }))} />}
        </FormField>
      </Group>

      <Group
        title="Days, weeks and sessions"
        description={
          <>
            Days are counted in {draft.timezone ?? "UTC, because no time zone is set"}.{" "}
            <Link href="/settings/profile#time-zone" className={LINK}>
              Change the time zone
            </Link>
            . Time Machine uses the same values.
          </>
        }
      >
        <div className="grid gap-3 sm:grid-cols-2">
          <FormField label="Weeks start on">
            {(c) => (
              <SelectField
                {...c}
                value={draft.week_starts}
                onValueChange={(week_starts) => set({ week_starts })}
                options={[
                  { value: "monday", label: "Monday" },
                  { value: "sunday", label: "Sunday" },
                ]}
              />
            )}
          </FormField>
          <FormField label="A new session starts after" hint={`Without music for this long. ${SESSION_GAP[0]} to ${SESSION_GAP[1]} minutes.`} error={errors.session_gap_min}>
            {(c) => <NumberInput {...c} value={draft.session_gap_min} onValueChange={(session_gap_min) => set({ session_gap_min })} suffix="min" data-testid="insights-pref-gap" />}
          </FormField>
        </div>
      </Group>

      {insightsPageBuilt("taste") && (
        <Group title="Taste">
          <Toggle title="Show how varied my listening is" description="One number from 0 to 100, with what goes into it. Off until you turn it on." checked={draft.diversity_score} onChange={(diversity_score) => set({ diversity_score })} />
        </Group>
      )}

      {insightsPageBuilt("discovery") && (
        <Group title="Recommendations">
          <Toggle title="Remember what was recommended to me" description="Which recommendations you saw and played, so Discovery can say how they did." checked={draft.record_outcomes} onChange={(record_outcomes) => set({ record_outcomes })} />
          <Toggle
            title="Use this to improve recommendations"
            description="Lists you never choose from get less room, and a skip weighs less. Off until you turn it on."
            checked={draft.learn_from_outcomes}
            onChange={(learn_from_outcomes) => set({ learn_from_outcomes })}
            disabled={!draft.record_outcomes}
          />
        </Group>
      )}

      {notifies && (
        <Group title="Achievements and notifications">
          {insightsPageBuilt("achievements") && (
            <>
              <Toggle title="Achievements" description="Milestones of your listening, shown only to you." checked={draft.achievements} onChange={(achievements) => set({ achievements })} />
              <Toggle
                title="Notify me about them"
                description="Off until you turn it on."
                checked={draft.achievement_notifications}
                onChange={(achievement_notifications) => set({ achievement_notifications })}
                disabled={!draft.achievements}
              />
            </>
          )}
          <Toggle
            title="Quiet hours"
            description="Your webhooks and modules get Insights’ notifications only when they end, in your time zone. In Sonara they’re there at once."
            checked={quiet.enabled}
            onChange={(enabled) => set({ quiet_hours: { ...quiet, enabled } })}
          />
          {quiet.enabled && (
            <div className="grid max-w-md gap-3 sm:grid-cols-2">
              <FormField label="From" error={errors["quiet_hours.start"]}>
                {(c) => <Input {...c} type="time" value={quiet.start} onChange={(e) => set({ quiet_hours: { ...quiet, start: e.target.value } })} />}
              </FormField>
              <FormField label="Until" error={errors["quiet_hours.end"]}>
                {(c) => <Input {...c} type="time" value={quiet.end} onChange={(e) => set({ quiet_hours: { ...quiet, end: e.target.value } })} />}
              </FormField>
            </div>
          )}
        </Group>
      )}

      {insightsPageBuilt("shared") && (
        <Group title="Sharing" description="Nothing of yours is shared until you share it.">
          <ul className="flex flex-wrap gap-x-6 gap-y-2 text-sm">
            {SHARING_LINKS.map((l) => (
              <li key={l.href}>
                <Link href={l.href} className={LINK}>
                  {l.label}
                </Link>
              </li>
            ))}
          </ul>
        </Group>
      )}

      <Group
        title="Privacy"
        anchor="privacy"
        description={
          <>
            Whether plays are recorded at all, how long they’re kept and deleting them is in{" "}
            <Link href="/settings/privacy" className={LINK}>
              Privacy
            </Link>
            .
          </>
        }
      >
        <Toggle title="Keep the name of the device" description="With each play, so you can see where you listen. Off: only what kind of device it was." checked={draft.device_names} onChange={(device_names) => set({ device_names })} />
        <Toggle title="Report playback problems" description="How long playing took to start, stalls and errors, without your name or what was playing." checked={draft.diagnostics} onChange={(diagnostics) => set({ diagnostics })} />
        <Toggle
          title="Send plays to connected services while my history is off"
          description="Scrobbling and modules you share plays with get them even when Sonara itself doesn’t record them."
          checked={draft.share_plays_with_services}
          onChange={(share_plays_with_services) => set({ share_plays_with_services })}
        />
      </Group>

      <SaveRow dirty={dirty} pending={save.isPending} label="Save preferences" onUndo={() => setDraft(saved)} testId="insights-pref-save" />
    </form>
  );
}

function Preferences() {
  const query = useInsightsPreferences();
  if (query.isPending)
    return (
      <LoadingRegion label="Loading your preferences">
        <ListSkeleton rows={3} />
      </LoadingRegion>
    );
  if (query.isError) return <ErrorState error={query.error} title="Couldn’t load your preferences" onRetry={() => void query.refetch()} />;
  return (
    <>
      {!query.data.available && <Note testId="insights-server-off">Insights is turned off for this server. Your preferences count again once an administrator turns it on.</Note>}
      <PreferencesForm saved={query.data} />
    </>
  );
}

// --- administrators --------------------------------------------------------------------------------------------------------

/** What "Keep for good" goes back to when it's taken off: two years, or the shortest allowed. */
const KEEP_AGAIN = 730;

function KeepField({ setting, value, error, onChange }: { setting: KeepSetting; value: number | null; error?: string; onChange: (value: number | null) => void }) {
  const id = useId();
  const range = `${setting.min.toLocaleString("en-US")} to ${setting.max.toLocaleString("en-US")} days.`;
  return (
    <div className="grid content-start gap-2">
      <FormField label={setting.label} hint={`${setting.hint} ${range}`} error={error}>
        {(c) => <NumberInput {...c} value={value} onValueChange={onChange} suffix="days" disabled={value === null} className="max-w-48" />}
      </FormField>
      {setting.forever && (
        <div className="flex min-h-6 items-center gap-2">
          <Checkbox id={id} checked={value === null} onCheckedChange={(on) => onChange(on === true ? null : Math.max(setting.min, KEEP_AGAIN))} />
          <Label htmlFor={id} className="font-normal">
            Keep for good<span className="sr-only">: {setting.label}</span>
          </Label>
        </div>
      )}
    </div>
  );
}

function ServerField({ setting, draft, errors, set }: { setting: ServerSetting; draft: InsightsServerSettings; errors: Record<string, string>; set: (changes: Partial<InsightsServerSettings>) => void }) {
  switch (setting.type) {
    case "switch":
      return <Toggle title={setting.label} description={setting.hint} checked={draft[setting.key]} onChange={(v) => set({ [setting.key]: v })} testId={`insights-server-${setting.key}`} />;
    case "number":
      return (
        <FormField label={setting.label} hint={`${setting.hint} ${setting.min.toLocaleString("en-US")} to ${setting.max.toLocaleString("en-US")}.`} error={errors[setting.key]}>
          {(c) => <NumberInput {...c} value={draft[setting.key]} onValueChange={(v) => set({ [setting.key]: v })} suffix={setting.unit} className="max-w-48" data-testid={`insights-server-${setting.key}`} />}
        </FormField>
      );
    case "choice":
      return (
        <FormField label={setting.label} hint={setting.hint}>
          {(c) => <SelectField {...c} value={draft[setting.key]} onValueChange={(v) => set({ [setting.key]: v })} options={setting.options} className="max-w-64" />}
        </FormField>
      );
    case "keep":
      return <KeepField setting={setting} value={draft.retention[setting.key]} error={errors[`retention.${setting.key}`]} onChange={(v) => set({ retention: { ...draft.retention, [setting.key]: v } })} />;
  }
}

function ServerForm({ saved, groups }: { saved: InsightsServerSettings; groups: ServerGroup[] }) {
  const queryClient = useQueryClient();
  const [draft, setDraft] = useDraft(saved);
  const [tried, setTried] = useState(false);
  const [refused, setRefused] = useState<Record<string, string>>({});
  const [asking, setAsking] = useState<RetentionKey[] | null>(null);
  const problems = serverProblems(draft, groups);
  const errors = { ...(tried ? problems : {}), ...refused };
  const dirty = !same(draft, saved);
  const unknown = useInsightsPreferences().isError;
  const on = useInsightsOn() || unknown; // then the count says itself what's wrong
  const limitsValid = !Object.keys(problems).some((field) => field.startsWith("retention."));
  const limits = useLimitsPreview(draft.retention, on && limitsValid && insightsPageBuilt("retention"));
  const set = (changes: Partial<InsightsServerSettings>) => {
    setDraft({ ...draft, ...changes });
    setRefused({});
  };
  const save = useMutation({
    mutationFn: () => serverSettingsApi.save(draft),
    onSuccess: (next) => {
      queryClient.setQueryData(serverSettingsKey, next);
      // what counts, how long a question may take, and whether the pages are there at all
      void queryClient.invalidateQueries({ queryKey: insightsKeys.all });
      void queryClient.invalidateQueries({ queryKey: ["workspace"] });
      setTried(false);
      toast.success(next.enabled ? "Saved." : "Saved. Insights is off for everyone; plays are still recorded.");
    },
    onError: (error) => {
      if (isApiError(error) && error.status === 422) setRefused(error.fieldErrors as Record<string, string>);
      toast.error(errorMessage(error, "Couldn’t save the settings."));
    },
  });
  return (
    <form
      className="grid gap-4"
      noValidate
      data-testid="insights-server-settings"
      onSubmit={(e) => {
        e.preventDefault();
        setTried(true);
        if (Object.keys(problems).length > 0) return;
        const shorter = shortened(saved.retention, draft.retention);
        const harmless = limits.data && !limits.waiting && !takenBy(limits.data, draft.retention).some((item) => shorter.includes(item.key));
        if (shorter.length > 0 && !harmless) setAsking(shorter);
        else save.mutate();
      }}
    >
      <Group title="Insights on this server">
        <Toggle
          title="Insights is on"
          description="Off: the pages are gone for everyone and the Statistics page is in their place."
          checked={draft.enabled}
          onChange={(enabled) => set({ enabled })}
          testId="insights-server-enabled"
        />
        <OffMeans everyone />
      </Group>
      {groups.map((g) => {
        const switches = g.settings.filter((s) => s.type === "switch");
        const rest = g.settings.filter((s) => s.type !== "switch");
        return (
          <Group key={g.id} title={g.title} description={g.description} testId={`insights-server-group-${g.id}`} anchor={g.id}>
            {switches.map((s) => (
              <ServerField key={s.key} setting={s} draft={draft} errors={errors} set={set} />
            ))}
            {rest.length > 0 && (
              <div className="grid gap-4 sm:grid-cols-2">
                {rest.map((s) => (
                  <ServerField key={s.key} setting={s} draft={draft} errors={errors} set={set} />
                ))}
              </div>
            )}
            {g.id === "retention" && <LimitsEffect draft={draft.retention} saved={saved.retention} on={on} valid={limitsValid} preview={limits} />}
          </Group>
        );
      })}
      <SaveRow dirty={dirty} pending={save.isPending} label="Save server settings" onUndo={() => setDraft(saved)} testId="insights-server-save" />
      {asking && <ShorterLimits keys={asking} draft={draft.retention} on={on} preview={limits} save={() => save.mutateAsync()} onClose={() => setAsking(null)} />}
    </form>
  );
}

function ServerSettings() {
  const query = useQuery({ queryKey: serverSettingsKey, queryFn: serverSettingsApi.get });
  const mine = useInsightsPreferences(); // whether Insights can count what a limit would take
  if (query.isPending || mine.isPending) return <ListSkeleton rows={4} />;
  if (query.isError) return <ErrorState error={query.error} title="Couldn’t load the server settings" onRetry={() => void query.refetch()} />;
  return <ServerForm saved={query.data} groups={offeredGroups(insightsPageBuilt)} />;
}

export function InsightsSettingsPage() {
  const admin = hasPermission(useCurrentUser(), "system.manage");
  const mine = useInsightsPreferences().isPending;
  const server = useQuery({ queryKey: serverSettingsKey, queryFn: serverSettingsApi.get, enabled: admin }).isPending;
  useHashScroll(!mine && !(admin && server)); // what an address points to is there once everything above it is
  return (
    <div className="grid min-w-0 gap-5" data-testid="insights-settings">
      <h2 className="text-lg font-semibold tracking-tight">Your preferences</h2>
      <Preferences />
      <ModulesSection />
      <Group title="Data quality" description="Whether your numbers are right, and how much is known about the plays they are made from.">
        <Button asChild variant="outline" className="justify-self-start">
          <Link href={DATA_QUALITY}>Open data quality</Link>
        </Button>
      </Group>
      {admin && (
        <>
          <h2 className="pt-2 text-lg font-semibold tracking-tight">For administrators</h2>
          <ServerSettings />
        </>
      )}
    </div>
  );
}
