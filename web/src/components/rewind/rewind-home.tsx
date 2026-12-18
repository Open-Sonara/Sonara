"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Brain, CalendarDays, Clock, Globe2, Settings2, Swords, Trophy } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useMemo, useState, type FormEvent } from "react";
import { PageHeader } from "@/components/layout/page-header";
import { HistoricalRewindLink } from "@/components/timemachine/rewind/historical-rewind-link";
import { useSavePreferences } from "@/components/settings/use-preferences";
import { Button } from "@/components/ui/button";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { rewindApi } from "@/lib/api/endpoints";
import { queryKeys } from "@/lib/api/query-keys";
import type { RewindArchiveItem, RewindWeek } from "@/lib/api/types";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { COLLECTION_INSIGHTS } from "@/lib/collections/insights";
import { QUALITY_INSIGHTS } from "@/lib/quality/automation";
import { WATCH_INSIGHTS } from "@/lib/watch/automation";
import { browserTimeZone, customKey, difficultyLabel, monthKey, monthName, periodTitle, plural, quarterKey, reportTitle, rewindHref, rewindPreferences, toggleHiddenCard, VERSION_INSIGHTS, weekKey, weekKeyOfDay, weekRange, weeksByYear, yearKey } from "@/lib/rewind/rewind";
import { cn } from "@/lib/utils";
import { formatDateTime } from "@/lib/utils/format";

const DISMISS_KEY = "sonara.rewind.tz-dismissed";

function readDismissed(): boolean {
  try {
    return window.localStorage.getItem(DISMISS_KEY) === "1";
  } catch {
    return false;
  }
}

/** Offers the browser's time zone when none is set, so days start at the listener's midnight. */
function TimeZoneOffer() {
  const { preferences, save, mutation } = useSavePreferences();
  const zone = useMemo(() => (typeof window === "undefined" ? null : browserTimeZone()), []);
  const [dismissed, setDismissed] = useState(() => (typeof window === "undefined" ? true : readDismissed()));
  if (!preferences || preferences.timezone || !zone || zone === "UTC" || dismissed) return null;
  return (
    <div className="flex flex-wrap items-center gap-3 rounded-2xl border bg-card p-4 text-sm" role="note" data-testid="rewind-timezone">
      <Globe2 className="size-4 shrink-0 text-muted-foreground" aria-hidden />
      <p className="min-w-0 flex-1 text-pretty">
        Rewind counts days in UTC because no time zone is set for you. Use <span className="font-medium">{zone}</span> so days start at your midnight? You can choose any zone in{" "}
        <Link href="/settings/profile#time-zone" className="underline underline-offset-2">
          Settings → Profile
        </Link>
        .
      </p>
      <div className="flex gap-2">
        <Button size="sm" disabled={mutation.isPending} onClick={() => void save({ timezone: zone }, { successMessage: `Rewind now uses ${zone}.` })}>
          Use {zone}
        </Button>
        <Button
          size="sm"
          variant="ghost"
          onClick={() => {
            setDismissed(true);
            try {
              window.localStorage.setItem(DISMISS_KEY, "1");
            } catch {
              // Not remembered in this browser; it asks again next time.
            }
          }}
        >
          Not now
        </Button>
      </div>
    </div>
  );
}

function Chip({ href, label, detail, testId }: { href: string; label: string; detail?: string; testId?: string }) {
  return (
    <Link
      href={href}
      className="inline-flex min-h-8 items-center gap-1.5 rounded-full border bg-background/40 px-3 py-1 text-sm outline-none transition-colors hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring"
      data-testid={testId}
    >
      {label}
      {detail && <span className="text-xs text-muted-foreground">{detail}</span>}
    </Link>
  );
}

function CustomRange() {
  const router = useRouter();
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [error, setError] = useState<string | null>(null);
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (!from || !to) return setError("Choose both days.");
    if (from > to) return setError("The first day comes after the last one.");
    const years = (Date.parse(to) - Date.parse(from)) / (365.25 * 86_400_000);
    if (years > 10) return setError("Ranges can be up to ten years long.");
    setError(null);
    router.push(`/rewind/${customKey(from, to)}`);
  };
  return (
    <form onSubmit={submit} noValidate className="grid gap-3 sm:grid-cols-[1fr_1fr_auto] sm:items-end" data-testid="rewind-custom">
      <FormField label="From">{(control) => <Input {...control} type="date" value={from} onChange={(e) => setFrom(e.target.value)} />}</FormField>
      <FormField label="To" error={error}>
        {(control) => <Input {...control} type="date" value={to} onChange={(e) => setTo(e.target.value)} />}
      </FormField>
      <Button type="submit" variant="outline">
        Show
      </Button>
    </form>
  );
}

/** Any week: pick a day and go to the ISO week it belongs to. */
function WeekPicker() {
  const router = useRouter();
  const [day, setDay] = useState("");
  const [error, setError] = useState<string | null>(null);
  const picked = weekKeyOfDay(day);
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (!picked) return setError("Choose a day.");
    setError(null);
    router.push(`/rewind/${picked}`);
  };
  return (
    <form onSubmit={submit} noValidate className="grid gap-3 sm:grid-cols-[minmax(0,16rem)_auto] sm:items-end" data-testid="rewind-week-picker">
      <FormField label="The week of" error={error} hint={picked ? periodTitle(picked) : "Weeks run from Monday to Sunday."}>
        {(control) => <Input {...control} type="date" value={day} onChange={(e) => setDay(e.target.value)} />}
      </FormField>
      <Button type="submit" variant="outline">
        Show
      </Button>
    </form>
  );
}

/** Weeks with listening, per (ISO) year, folded away so the page stays short. */
function WeekList({ weeks }: { weeks: RewindWeek[] }) {
  const groups = weeksByYear(weeks);
  if (groups.length === 0) return null;
  return (
    <div className="grid gap-2" data-testid="rewind-weeks">
      {groups.map((g, i) => (
        <details key={g.year} open={i === 0} className="min-w-0 rounded-xl border px-3 py-2">
          <summary className="cursor-pointer rounded-sm text-sm font-medium outline-none focus-visible:ring-2 focus-visible:ring-ring">
            Weeks of {g.year} <span className="font-normal text-muted-foreground">({g.weeks.length})</span>
          </summary>
          <ul className="mt-2 flex flex-wrap gap-1.5" aria-label={`Weeks of ${g.year} with listening`}>
            {g.weeks.map((w) => (
              <li key={w.key}>
                <Chip href={`/rewind/${w.key}`} label={`W${w.week}`} detail={weekRange(w.first_day)} />
              </li>
            ))}
          </ul>
        </details>
      ))}
    </div>
  );
}

function PeriodPicker() {
  const periods = useQuery({ queryKey: queryKeys.rewindPeriods, queryFn: () => rewindApi.periods() });
  const now = new Date();
  const lastWeek = new Date(now.getFullYear(), now.getMonth(), now.getDate() - 7);
  return (
    <section aria-labelledby="rewind-periods-title" className="grid min-w-0 gap-4 rounded-3xl border bg-card p-5 md:p-6" data-testid="rewind-periods">
      <h2 id="rewind-periods-title" className="text-base font-semibold tracking-tight">
        Choose a period
      </h2>
      <div className="flex flex-wrap gap-2">
        <Chip href={`/rewind/${weekKey(now)}`} label="This week" detail={weekKey(now)} testId="rewind-this-week" />
        <Chip href={`/rewind/${weekKey(lastWeek)}`} label="Last week" />
        <Chip href={`/rewind/${monthKey(now.getFullYear(), now.getMonth() + 1)}`} label="This month" />
        <Chip href={`/rewind/${yearKey(now.getFullYear())}`} label="This year" />
        <Chip href="/rewind/all" label="All time" testId="rewind-all-time" />
      </div>
      {periods.isPending ? (
        <Skeleton className="h-24" />
      ) : periods.isError ? (
        <ErrorState error={periods.error} title="Couldn’t load your periods" onRetry={() => void periods.refetch()} />
      ) : periods.data.years.length === 0 ? (
        <p className="text-sm text-muted-foreground">No listening recorded yet. Once you play music, your years, quarters and months appear here.</p>
      ) : (
        <ul className="grid gap-4" aria-label="Years with listening">
          {periods.data.years.map((y) => (
            <li key={y.year} className="grid min-w-0 gap-2 border-t pt-4 first:border-t-0 first:pt-0">
              <div className="flex flex-wrap items-baseline gap-x-3">
                <Link href={`/rewind/${yearKey(y.year)}`} className="rounded-sm text-2xl font-semibold tracking-tight outline-none hover:underline focus-visible:ring-2 focus-visible:ring-ring">
                  {y.year}
                </Link>
                <span className="text-sm text-muted-foreground">{plural(y.plays, "play")}</span>
              </div>
              <div className="flex flex-wrap gap-1.5" aria-label={`Quarters of ${y.year}`}>
                {y.quarters.map((q) => (
                  <Chip key={q.quarter} href={`/rewind/${quarterKey(y.year, q.quarter)}`} label={`Q${q.quarter}`} detail={q.plays.toLocaleString("en-US")} />
                ))}
              </div>
              <div className="flex flex-wrap gap-1.5" aria-label={`Months of ${y.year}`}>
                {y.months.map((m) => (
                  <Chip key={m.month} href={`/rewind/${monthKey(y.year, m.month)}`} label={monthName(m.month).slice(0, 3)} detail={m.plays.toLocaleString("en-US")} />
                ))}
              </div>
            </li>
          ))}
        </ul>
      )}
      <div className="grid gap-2 border-t pt-4">
        <h3 className="flex items-center gap-2 text-sm font-semibold">
          <CalendarDays className="size-4 text-muted-foreground" aria-hidden /> Any week
        </h3>
        <WeekPicker />
        {periods.data?.weeks && <WeekList weeks={periods.data.weeks} />}
      </div>
      <div className="grid gap-2 border-t pt-4">
        <h3 className="text-sm font-semibold">Any range</h3>
        <CustomRange />
      </div>
      {periods.data && (
        <p className="text-xs text-muted-foreground">
          Days are counted in {periods.data.tz}.{" "}
          <Link href="/settings/profile#time-zone" className="underline underline-offset-2">
            Change the time zone
          </Link>
        </p>
      )}
    </section>
  );
}

function Archive() {
  const archive = useQuery({ queryKey: queryKeys.rewindArchive, queryFn: rewindApi.archive });
  const items = archive.data?.items ?? [];
  const years = items.filter((i) => i.kind === "year" && i.available);
  const others = items.filter((i) => i.kind !== "year");
  return (
    <section aria-labelledby="rewind-archive-title" className="grid min-w-0 gap-4 rounded-3xl border bg-card p-5 md:p-6" data-testid="rewind-archive">
      <header className="grid gap-1">
        <h2 id="rewind-archive-title" className="text-base font-semibold tracking-tight">
          Archive
        </h2>
        <p className="text-sm text-muted-foreground text-pretty">
          Finished weeks, months, quarters and years are saved the first time they’re built and stay exactly as they were.
        </p>
      </header>
      {archive.isPending ? (
        <Skeleton className="h-24" />
      ) : archive.isError ? (
        <ErrorState error={archive.error} title="Couldn’t load the archive" onRetry={() => void archive.refetch()} />
      ) : items.length === 0 ? (
        <p className="text-sm text-muted-foreground">Nothing saved yet. Open a finished period, or wait for the next automatic save.</p>
      ) : (
        <>
          {years.length > 0 && (
            <div className="min-w-0 overflow-x-auto rounded-xl border" tabIndex={0} role="region" aria-label="Your years compared">
              <table className="w-full min-w-[32rem] text-sm">
                <caption className="sr-only">Your years compared</caption>
                <thead className="bg-muted/50 text-left text-xs text-muted-foreground">
                  <tr>
                    <th scope="col" className="px-3 py-2 font-medium">
                      Year
                    </th>
                    <th scope="col" className="px-3 py-2 text-right font-medium">
                      Minutes
                    </th>
                    <th scope="col" className="px-3 py-2 text-right font-medium">
                      Plays
                    </th>
                    <th scope="col" className="px-3 py-2 text-right font-medium">
                      Artists
                    </th>
                    <th scope="col" className="px-3 py-2 font-medium">
                      Top artist
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {years.map((y) => (
                    <tr key={y.period_key} className="border-t">
                      <th scope="row" className="px-3 py-2 text-left font-medium">
                        <Link href={`/rewind/${y.period_key}`} className="hover:underline">
                          {y.period_key}
                        </Link>
                        {y.counted_before && <span className="block text-xs font-normal text-muted-foreground">counted before {y.counted_before}</span>}
                      </th>
                      <td className="px-3 py-2 text-right tabular-nums">{y.minutes.toLocaleString("en-US")}</td>
                      <td className="px-3 py-2 text-right tabular-nums">{y.plays.toLocaleString("en-US")}</td>
                      <td className="px-3 py-2 text-right tabular-nums">{y.artists.toLocaleString("en-US")}</td>
                      <td className="px-3 py-2">{y.top_artist?.name ?? "—"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          {others.length > 0 && <ArchiveList items={others} label="Saved periods" />}
        </>
      )}
      <ScopedArchive />
    </section>
  );
}

/** Saved Rewinds of one artist or genre, when there are any. */
function ScopedArchive() {
  const archive = useQuery({ queryKey: queryKeys.rewindScopedArchive, queryFn: rewindApi.scopedArchive });
  const items = archive.data?.items ?? [];
  if (items.length === 0) return null;
  return (
    <div className="grid min-w-0 gap-2 border-t pt-4" data-testid="rewind-archive-scoped">
      <h3 className="text-sm font-semibold">Artists and genres</h3>
      <ArchiveList items={items} label="Saved Rewinds of artists and genres" />
    </div>
  );
}

function ArchiveList({ items, label }: { items: RewindArchiveItem[]; label: string }) {
  return (
    <ul className="grid gap-2 sm:grid-cols-2" aria-label={label}>
      {items.map((i) => (
        <li key={`${i.period_key}|${i.scope?.id ?? ""}`}>
          <Link
            href={rewindHref(i.period_key, i.scope)}
            className={cn("grid min-w-0 gap-0.5 rounded-xl border px-3 py-2 outline-none transition-colors hover:bg-accent/50 focus-visible:ring-2 focus-visible:ring-ring", !i.available && "border-dashed")}
          >
            <span className="text-sm font-medium">{reportTitle(i.period_key, i.scope)}</span>
            <span className="text-xs text-muted-foreground">
              {i.available ? `${plural(i.minutes, "minute")} · ${plural(i.plays, "play")}${i.top_artist ? ` · ${i.top_artist.name}` : ""}` : "Not enough listening"}
              {i.counted_before ? ` · counted before ${i.counted_before}` : ""}
            </span>
          </Link>
        </li>
      ))}
    </ul>
  );
}

function Games() {
  const achievements = useQuery({ queryKey: queryKeys.rewindAchievements, queryFn: rewindApi.achievements });
  const scores = Object.entries(achievements.data?.high_scores ?? {});
  return (
    <section aria-labelledby="rewind-games-title" className="grid min-w-0 gap-4 rounded-3xl border bg-card p-5 md:p-6" data-testid="rewind-games">
      <h2 id="rewind-games-title" className="text-base font-semibold tracking-tight">
        Quizzes and challenges
      </h2>
      <div className="flex flex-wrap gap-2">
        <Button asChild>
          <Link href="/rewind/quiz">
            <Brain aria-hidden /> Take a quiz
          </Link>
        </Button>
        <Button asChild variant="outline">
          <Link href="/rewind/challenge">
            <Swords aria-hidden /> Challenges
          </Link>
        </Button>
      </div>
      <div className="grid gap-2" data-testid="rewind-achievements">
        <h3 className="flex items-center gap-2 text-sm font-semibold">
          <Trophy className="size-4 text-muted-foreground" aria-hidden /> Achievements
        </h3>
        {achievements.isPending ? (
          <Skeleton className="h-16" />
        ) : achievements.isError ? (
          <ErrorState error={achievements.error} title="Couldn’t load your achievements" onRetry={() => void achievements.refetch()} />
        ) : (
          <>
            <ul className="grid gap-1.5 sm:grid-cols-2">
              {achievements.data.items.map((a) => (
                <li key={a.code} className={cn("flex items-center gap-2 rounded-xl border px-3 py-2 text-sm", !a.earned_at && "text-muted-foreground")}>
                  <Trophy className={cn("size-4 shrink-0", a.earned_at ? "text-brand-text" : "opacity-40")} aria-hidden />
                  <span className="min-w-0 flex-1">{a.name}</span>
                  <span className="text-xs">{a.earned_at ? formatDateTime(a.earned_at) : "Not yet"}</span>
                </li>
              ))}
            </ul>
            <p className="flex flex-wrap items-center gap-x-3 gap-y-1 text-sm">
              <Clock className="size-4 text-muted-foreground" aria-hidden />
              {scores.length === 0 ? (
                <span className="text-muted-foreground">No high scores yet.</span>
              ) : (
                scores.map(([d, s]) => (
                  <span key={d}>
                    {difficultyLabel(d)}: <span className="font-medium tabular-nums">{(s ?? 0).toLocaleString("en-US")}</span>
                  </span>
                ))
              )}
            </p>
          </>
        )}
      </div>
    </section>
  );
}

/** The listener's Rewind choices: the personality (on by default), each version insight (on by default) and where
 * the time zone is set. */
function RewindSettings() {
  const queryClient = useQueryClient();
  const currentUser = useCurrentUser();
  const canCollect = hasPermission(currentUser, "collections.use");
  const canUseQuality = hasPermission(currentUser, "quality.use");
  const { preferences, save, mutation } = useSavePreferences();
  const { showPersonality, hiddenCards } = rewindPreferences(preferences);
  const pendingPrefs = mutation.isPending && mutation.variables?.preferences ? rewindPreferences({ preferences: mutation.variables.preferences }) : null;
  const pending = pendingPrefs ? pendingPrefs.showPersonality : null;
  const hidden = pendingPrefs ? pendingPrefs.hiddenCards : hiddenCards;
  const saveRewind = async (changes: Record<string, unknown>, successMessage: string) => {
    if (!preferences) return;
    const current = (preferences.preferences.rewind ?? {}) as Record<string, unknown>;
    const ok = await save({ preferences: { ...preferences.preferences, rewind: { ...current, ...changes } } }, { successMessage });
    if (ok) void queryClient.invalidateQueries({ queryKey: queryKeys.rewindAll });
  };
  const toggle = (show: boolean) =>
    saveRewind({ show_personality: show }, show ? "Your listening personality is shown again." : "Your listening personality is hidden.");
  const toggleInsight = (type: string, label: string, show: boolean) =>
    saveRewind({ hidden_cards: toggleHiddenCard(hiddenCards, type, show) }, show ? `“${label}” is shown again.` : `“${label}” is hidden.`);
  return (
    <section aria-labelledby="rewind-settings-title" className="grid min-w-0 gap-3 rounded-3xl border bg-card p-5 md:p-6" data-testid="rewind-settings">
      <h2 id="rewind-settings-title" className="flex items-center gap-2 text-base font-semibold tracking-tight">
        <Settings2 className="size-4 text-muted-foreground" aria-hidden /> Your Rewind
      </h2>
      <SwitchRow
        className="py-0"
        title="Show my listening personality"
        description="A just-for-fun label like The Night Owl, explained by the patterns that earned it. When off, it’s left out of your stories, the archive and share cards. Saved Rewinds keep it, so turning this back on shows it again."
        control={(p) => (
          <Switch {...p} checked={pending ?? showPersonality} disabled={!preferences || mutation.isPending} onCheckedChange={(v) => void toggle(v)} data-testid="rewind-show-personality" />
        )}
      />
      <fieldset className="grid min-w-0 gap-1 border-t pt-3" data-testid="rewind-version-insights">
        <legend className="pt-3 text-sm font-medium">Version insights</legend>
        <p className="text-sm text-muted-foreground">
          Stories about covers, remixes and other versions of songs. Turn off the ones you don’t want; saved Rewinds keep them, so turning one back on shows it again.
        </p>
        {VERSION_INSIGHTS.map((insight) => (
          <SwitchRow
            key={insight.type}
            className="py-1"
            title={insight.label}
            description={insight.description}
            control={(p) => (
              <Switch
                {...p}
                checked={!hidden.includes(insight.type)}
                disabled={!preferences || mutation.isPending}
                onCheckedChange={(v) => void toggleInsight(insight.type, insight.label, v)}
                data-testid={`rewind-insight-${insight.type}`}
              />
            )}
          />
        ))}
      </fieldset>
      {canCollect && (
        <fieldset className="grid min-w-0 gap-1 border-t pt-3" data-testid="rewind-collection-insights-settings">
          <legend className="pt-3 text-sm font-medium">Collection insights</legend>
          <p className="text-sm text-muted-foreground">
            What you completed collecting, shown apart from your listening. Turn off the ones you don’t want; share cards leave them out unless you add them.
          </p>
          {COLLECTION_INSIGHTS.map((insight) => (
            <SwitchRow
              key={insight.type}
              className="py-1"
              title={insight.label}
              description={insight.description}
              control={(p) => (
                <Switch
                  {...p}
                  checked={!hidden.includes(insight.type)}
                  disabled={!preferences || mutation.isPending}
                  onCheckedChange={(v) => void toggleInsight(insight.type, insight.label, v)}
                  data-testid={`rewind-insight-${insight.type}`}
                />
              )}
            />
          ))}
        </fieldset>
      )}
      <fieldset className="grid min-w-0 gap-1 border-t pt-3" data-testid="rewind-quality-insights-settings">
        <legend className="pt-3 text-sm font-medium">Sound quality insights</legend>
        <p className="text-sm text-muted-foreground">
          {canUseQuality ? "The library’s quality changes and the quality of what you played." : "The quality of what you played."} Turn off the ones you don’t want; share cards leave them out unless you add them.
        </p>
        {QUALITY_INSIGHTS.filter((insight) => canUseQuality || !insight.library).map((insight) => (
          <SwitchRow
            key={insight.type}
            className="py-1"
            title={insight.label}
            description={insight.description}
            control={(p) => (
              <Switch
                {...p}
                checked={!hidden.includes(insight.type)}
                disabled={!preferences || mutation.isPending}
                onCheckedChange={(v) => void toggleInsight(insight.type, insight.label, v)}
                data-testid={`rewind-insight-${insight.type}`}
              />
            )}
          />
        ))}
      </fieldset>
      <fieldset className="grid min-w-0 gap-1 border-t pt-3" data-testid="rewind-watch-insights-settings">
        <legend className="pt-3 text-sm font-medium">Sonara Watch insights</legend>
        <p className="text-sm text-muted-foreground">
          What Sonara Watch discovered for you, what was acquired and what you then listened to, kept apart. Turn off the ones you don’t want; share cards leave them out.
        </p>
        {WATCH_INSIGHTS.map((insight) => (
          <SwitchRow
            key={insight.type}
            className="py-1"
            title={insight.label}
            description={insight.description}
            control={(p) => (
              <Switch
                {...p}
                checked={!hidden.includes(insight.type)}
                disabled={!preferences || mutation.isPending}
                onCheckedChange={(v) => void toggleInsight(insight.type, insight.label, v)}
                data-testid={`rewind-insight-${insight.type}`}
              />
            )}
          />
        ))}
      </fieldset>
      <p className="text-sm text-muted-foreground">
        Time zone: <span className="font-medium text-foreground">{preferences?.timezone ?? "UTC (not set)"}</span>.{" "}
        <Link href="/settings/profile#time-zone" className="underline underline-offset-2">
          Change it in Settings
        </Link>
        . Saved Rewinds keep the zone they were made in until you regenerate them.
      </p>
    </section>
  );
}

export function RewindHome() {
  return (
    <div className="grid min-w-0 gap-6 pt-4" data-testid="rewind-home">
      <PageHeader
        title="Rewind"
        description="Your listening on this server, told as a story: for a week, month, quarter, year, all time or any range. Only you can see it, and nobody is compared with anyone."
        className="pb-0"
        actions={<HistoricalRewindLink />}
      />
      <TimeZoneOffer />
      <PeriodPicker />
      <Archive />
      <Games />
      <RewindSettings />
    </div>
  );
}
