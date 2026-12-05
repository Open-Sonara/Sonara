"use client";

/**
 * Sonara Watch (Phase 37), WN: `/watch/upcoming` (moved from `/collections/upcoming`): releases still to come of
 * what the person follows or monitors, soonest first; a month or year date after the dated releases of its period.
 * They're announcements: nothing can be played or requested until they come out.
 */
import { useQuery } from "@tanstack/react-query";
import { CalendarClock } from "lucide-react";
import { useState } from "react";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { type CalendarFilters, dateLabel, notifyApi, notifyKeys } from "@/lib/watch/notify";
import type { ReleaseSummary } from "@/lib/watch/types";
import { NotifyIntro, ReleaseRow, RemindButton, useReminderMap } from "./common";

type Scope = "all" | "followed" | "monitored";
type Sureness = "all" | "confirmed" | "provisional";

const DAYS = [
  { value: "30", label: "Next 30 days" },
  { value: "90", label: "Next 3 months" },
  { value: "180", label: "Next 6 months" },
  { value: "365", label: "Next 12 months" },
];
const SCOPES: { value: Scope; label: string }[] = [
  { value: "all", label: "Everything you follow or monitor" },
  { value: "followed", label: "Artists you follow" },
  { value: "monitored", label: "What you monitor" },
];
const SURENESS: { value: Sureness; label: string }[] = [
  { value: "all", label: "Any date" },
  { value: "confirmed", label: "Confirmed days only" },
  { value: "provisional", label: "Unconfirmed or not yet a day" },
];

/** The list's filters as the API's. */
export function upcomingFilters(scope: Scope, sureness: Sureness): CalendarFilters {
  return {
    followed: scope === "followed" ? true : undefined,
    monitored: scope === "monitored" ? true : undefined,
    confirmed: sureness === "all" ? undefined : sureness === "confirmed",
  };
}

/** Releases grouped by the month (or year) they're expected in, in the order given. */
export function groupByPeriod(items: ReleaseSummary[]): { label: string; items: ReleaseSummary[] }[] {
  const groups: { label: string; items: ReleaseSummary[] }[] = [];
  for (const r of items) {
    const label = r.date ? (r.date.length >= 7 ? dateLabel(r.date.slice(0, 7), "month") : dateLabel(r.date, "year")) : "Date not announced";
    const last = groups[groups.length - 1];
    if (last && last.label === label) last.items.push(r);
    else groups.push({ label, items: [r] });
  }
  return groups;
}

export function UpcomingReleasesPage() {
  const [days, setDays] = useState("90");
  const [scope, setScope] = useState<Scope>("all");
  const [sureness, setSureness] = useState<Sureness>("all");
  const params = { days: Number(days), limit: 500, ...upcomingFilters(scope, sureness) };
  const list = useQuery({ queryKey: notifyKeys.upcoming(params), queryFn: () => notifyApi.upcoming(params) });
  const reminders = useReminderMap();
  const items = list.data?.items ?? [];
  return (
    <div className="grid min-w-0 gap-4" data-testid="upcoming-releases-page">
      <NotifyIntro
        title="Upcoming releases"
        description="Releases on the way from artists you follow or monitor, soonest first. A date known only to the month or year is shown as such and comes after the dated releases of that period. They’re announcements: nothing can be played or requested until they come out."
      />
      <div className="grid gap-3 sm:grid-cols-3" role="group" aria-label="Filter upcoming releases">
        <FormField label="How far ahead">{(control) => <SelectField {...control} value={days} onValueChange={setDays} options={DAYS} />}</FormField>
        <FormField label="Whose releases">{(control) => <SelectField {...control} value={scope} onValueChange={setScope} options={SCOPES} />}</FormField>
        <FormField label="Dates">{(control) => <SelectField {...control} value={sureness} onValueChange={setSureness} options={SURENESS} />}</FormField>
      </div>
      {list.isPending ? (
        <ListSkeleton rows={4} />
      ) : list.isError ? (
        <ErrorState error={list.error} title="Couldn’t load upcoming releases" onRetry={() => void list.refetch()} />
      ) : items.length === 0 ? (
        <EmptyState
          icon={CalendarClock}
          title="No releases on the way"
          description="Follow or monitor artists, and when a catalog lists one of their releases with a date ahead, it shows up here until it comes out."
        />
      ) : (
        <div className="grid gap-5">
          {groupByPeriod(items).map((group, index) => (
            <section key={group.label} aria-labelledby={`upcoming-period-${index}`} className="grid gap-2">
              <h3 id={`upcoming-period-${index}`} className="text-sm font-medium text-muted-foreground">
                {group.label}
              </h3>
              <ul className="divide-y rounded-2xl border bg-card" aria-label={`Releases expected in ${group.label}`}>
                {group.items.map((r) => (
                  <ReleaseRow key={r.release_group_id} release={r} actions={<RemindButton release={r} reminders={reminders.get(r.release_group_id) ?? []} />} />
                ))}
              </ul>
            </section>
          ))}
        </div>
      )}
    </div>
  );
}
