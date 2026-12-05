"use client";

/**
 * Sonara Watch (Phase 37), WN: what the upcoming list, the calendar and the reminder controls share: a section
 * intro, one release as a row (its date at its real precision, how sure the date is, its state for you) and the
 * "Remind me" control. Releases link to their Watch page; artists to their artist page.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { BellOff, BellRing } from "lucide-react";
import Link from "next/link";
import type { ReactNode } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage } from "@/lib/api/errors";
import type { UUID } from "@/lib/api/types";
import { watchKeys } from "@/lib/watch/api";
import { expectedText, notifyApi, notifyKeys, offsetText, type ReminderView, uncertainText } from "@/lib/watch/notify";
import { LIFECYCLE_LABELS, type ReleaseSummary } from "@/lib/watch/types";

export function NotifyIntro({ title, description, extra, testId }: { title: string; description: ReactNode; extra?: ReactNode; testId?: string }) {
  return (
    <div className="flex flex-wrap items-end justify-between gap-3" data-testid={testId}>
      <div className="grid max-w-2xl gap-1">
        <h2 className="text-lg font-semibold tracking-tight">{title}</h2>
        <p className="text-sm text-pretty text-muted-foreground">{description}</p>
      </div>
      {extra}
    </div>
  );
}

const TYPE_NAMES: Record<string, string> = { album: "Album", single: "Single", ep: "EP", broadcast: "Broadcast", other: "Release" };

/** "Album · live, compilation". */
export function releaseKind(release: Pick<ReleaseSummary, "primary_type" | "secondary_types">): string {
  const main = TYPE_NAMES[release.primary_type ?? ""] ?? "Release";
  const extra = release.secondary_types.map((t) => t.replace(/_/g, " "));
  return extra.length ? `${main} · ${extra.join(", ")}` : main;
}

export function ReleaseBadges({ release }: { release: ReleaseSummary }) {
  const unsure = uncertainText(release);
  const ended = ["cancelled", "withdrawn", "unavailable"].includes(release.lifecycle);
  return (
    <>
      {ended ? <ToneBadge tone="bad">{LIFECYCLE_LABELS[release.lifecycle]}</ToneBadge> : release.lifecycle === "delayed" ? <ToneBadge tone="warning">Delayed</ToneBadge> : null}
      {unsure && !ended && <ToneBadge tone="warning">{unsure}</ToneBadge>}
      {release.owned ? <ToneBadge tone="good">In your library</ToneBadge> : null}
      {/* "suggest" never acquires: only ask, wishlist and auto are acquisition */}
      {release.acquisition_mode && !["disabled", "suggest"].includes(release.acquisition_mode) && !release.owned ? <ToneBadge tone="neutral">{release.acquisition_mode === "auto" ? "Acquired automatically" : "Acquisition on"}</ToneBadge> : null}
    </>
  );
}

/** A release's artist: a link when it's in the library. */
export function ArtistName({ release }: { release: Pick<ReleaseSummary, "artist_id" | "artist_name"> }) {
  if (release.artist_id)
    return (
      <Link href={`/artists/${release.artist_id}`} className="underline-offset-4 hover:underline focus-visible:underline">
        {release.artist_name ?? "Artist"}
      </Link>
    );
  return <>{release.artist_name ?? "Unknown artist"}</>;
}

/** One release as a row of a list. `actions` sit at its end (the reminder control, usually). */
export function ReleaseRow({ release, actions, showDate = true }: { release: ReleaseSummary; actions?: ReactNode; showDate?: boolean }) {
  return (
    <li className="grid gap-2 px-4 py-3 sm:flex sm:flex-wrap sm:items-center sm:justify-between" data-testid="upcoming-release" data-release-id={release.release_group_id}>
      <div className="grid min-w-0 gap-0.5">
        <Link href={`/watch/releases/${release.release_group_id}`} className="truncate font-medium underline-offset-4 hover:underline focus-visible:underline">
          {release.title}
        </Link>
        <p className="text-xs text-muted-foreground">
          <ArtistName release={release} />
          {` · ${releaseKind(release)}`}
        </p>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <ReleaseBadges release={release} />
        {showDate && (
          <span className="text-sm tabular-nums" data-testid="upcoming-date">
            {expectedText(release)}
          </span>
        )}
        {actions}
      </div>
    </li>
  );
}

/** The person's reminders by release (everything but cancelled ones), for the reminder controls of a list. */
export function useReminderMap(enabled = true): Map<UUID, ReminderView[]> {
  const reminders = useQuery({ queryKey: notifyKeys.reminders(), queryFn: () => notifyApi.reminders(), enabled, retry: false });
  const map = new Map<UUID, ReminderView[]>();
  for (const r of reminders.data?.items ?? []) map.set(r.release_group_id, [...(map.get(r.release_group_id) ?? []), r]);
  return map;
}

/**
 * "Remind me" for a release still to come (your reminder offsets), or the reminders you have and "Stop reminders".
 * A month or year date gets reminders that wait for the day.
 */
export function RemindButton({ release, reminders }: { release: ReleaseSummary; reminders: ReminderView[] }) {
  const queryClient = useQueryClient();
  const pending = reminders.filter((r) => r.state === "pending");
  const refresh = () => void queryClient.invalidateQueries({ queryKey: watchKeys.reminders });
  const remind = useMutation({
    mutationFn: () => notifyApi.remind(release.release_group_id, null),
    onSuccess: (data) => {
      refresh();
      const waiting = data.items.filter((r) => r.state === "pending");
      toast.success(waiting.length ? `You’ll be reminded: ${waiting.map((r) => offsetText(r.offset_days).toLowerCase()).join(", ")}.` : "Reminder saved.");
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t set the reminder.")),
  });
  const stop = useMutation({
    mutationFn: async () => {
      for (const r of pending) await notifyApi.cancelReminder(r.id);
    },
    onSuccess: () => {
      refresh();
      toast.success(`No more reminders for ${release.title}.`);
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t stop the reminders.")),
  });
  if (pending.length > 0)
    return (
      <Button variant="outline" size="sm" className="h-8" onClick={() => stop.mutate()} disabled={stop.isPending} aria-label={`Stop reminders for ${release.title}`}>
        <BellOff aria-hidden />
        Stop reminders
      </Button>
    );
  return (
    <Button variant="outline" size="sm" className="h-8" onClick={() => remind.mutate()} disabled={remind.isPending} aria-label={`Remind me of ${release.title}`}>
      <BellRing aria-hidden />
      Remind me
    </Button>
  );
}
