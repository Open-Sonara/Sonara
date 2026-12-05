"use client";

/**
 * Sonara Watch (Phase 37), WN: the person's reminder for this release (remind me, the offsets, remove), shown while it's still to come. Owned by WN.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { BellOff, BellRing } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { ErrorState, ListSkeleton } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage, isApiError } from "@/lib/api/errors";
import type { UUID } from "@/lib/api/types";
import { watchKeys, watchPickerApi, watchPickerKeys } from "@/lib/watch/api";
import { expectedText, notifyApi, notifyKeys, offsetText, parseOffsets, REMINDER_STATE_LABELS, reminderText, stillToCome, todayIn } from "@/lib/watch/notify";
import { releaseKeys, watchReleaseApi } from "@/lib/watch/release";
import type { ReleaseSummary } from "@/lib/watch/types";
import type { ReleaseWatchPart, ReleaseWatchPartProps } from "./types";

const GONE = ["cancelled", "withdrawn"];

function ReleaseReminder({ release }: { release: ReleaseSummary }) {
  const queryClient = useQueryClient();
  const params = { release_group_id: release.release_group_id };
  const list = useQuery({ queryKey: notifyKeys.reminders(params), queryFn: () => notifyApi.reminders(params), retry: false });
  const [text, setText] = useState("");
  const parsed = text.trim() === "" ? null : parseOffsets(text);
  const invalid = text.trim() !== "" && parsed === null;
  const refresh = () => void queryClient.invalidateQueries({ queryKey: watchKeys.reminders });
  const remind = useMutation({
    mutationFn: () => notifyApi.remind(release.release_group_id, parsed),
    onSuccess: (data) => {
      refresh();
      setText("");
      const waiting = data.items.filter((r) => r.state === "pending");
      toast.success(waiting.length ? `You’ll be reminded: ${waiting.map((r) => offsetText(r.offset_days).toLowerCase()).join(", ")}.` : "Reminder saved.");
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t set the reminder.")),
  });
  const cancel = useMutation({
    mutationFn: (ids: UUID[]) => Promise.all(ids.map((id) => notifyApi.cancelReminder(id))),
    onSuccess: () => {
      refresh();
      toast.success("Reminder removed.");
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t remove the reminder.")),
  });
  const upcoming = stillToCome(release, todayIn(undefined));
  if (list.isPending) return <ListSkeleton rows={1} />;
  if (list.isError) return <ErrorState error={list.error} title="Couldn’t load your reminders" onRetry={() => void list.refetch()} />;
  const items = list.data.items.filter((r) => r.state === "pending" || r.state === "sent");
  const pending = items.filter((r) => r.state === "pending");
  if (!upcoming && items.length === 0)
    return (
      <p className="text-sm text-muted-foreground" data-testid="release-reminder-past">
        {GONE.includes(release.lifecycle) ? "This release was cancelled or withdrawn, so there’s nothing to remind you of." : "This release is already out. Reminders are for releases still to come."}
      </p>
    );
  return (
    <div className="grid gap-3" data-testid="release-reminder">
      <p className="text-sm text-muted-foreground">
        {expectedText(release)}.
        {release.date?.length === 10 ? " If the date changes, your reminders follow it." : " The day isn’t known yet: reminders wait for it, and follow the date if it changes."}
      </p>
      {items.length > 0 && (
        <ul className="divide-y rounded-xl border" aria-label={`Your reminders for ${release.title}`}>
          {items.map((r) => (
            <li key={r.id} className="flex flex-wrap items-center justify-between gap-2 px-3 py-2" data-testid="release-reminder-item" data-state={r.state}>
              <span className="text-sm tabular-nums">{reminderText(r)}</span>
              <span className="flex items-center gap-2">
                <ToneBadge tone={r.state === "pending" ? "good" : "neutral"}>{REMINDER_STATE_LABELS[r.state]}</ToneBadge>
                {r.state === "pending" && (
                  <Button variant="ghost" size="sm" className="h-8" disabled={cancel.isPending} onClick={() => cancel.mutate([r.id])} aria-label={`Remove the reminder ${reminderText(r)}`}>
                    Remove
                  </Button>
                )}
              </span>
            </li>
          ))}
        </ul>
      )}
      {upcoming && (
        <form
          className="grid gap-2 sm:max-w-md"
          onSubmit={(event) => {
            event.preventDefault();
            if (!invalid) remind.mutate();
          }}
        >
          <FormField
            label="Days before"
            optional
            error={invalid ? "Up to five whole numbers of days before, 0–365, like 7, 1, 0" : null}
            hint={parsed ? parsed.map(offsetText).join(", ") : "Empty: your reminder days. 0 is the release day."}
          >
            {(control) => <Input {...control} value={text} onChange={(e) => setText(e.target.value)} placeholder="7, 1, 0" inputMode="numeric" />}
          </FormField>
          <div className="flex flex-wrap gap-2">
            <Button type="submit" variant="outline" disabled={remind.isPending || invalid}>
              <BellRing aria-hidden />
              {pending.length > 0 ? "Change reminders" : "Remind me"}
            </Button>
            {pending.length > 1 && (
              <Button type="button" variant="ghost" disabled={cancel.isPending} onClick={() => cancel.mutate(pending.map((r) => r.id))}>
                <BellOff aria-hidden />
                Stop reminders
              </Button>
            )}
          </div>
        </form>
      )}
    </div>
  );
}

function ReminderPart({ releaseGroupId, albumId }: ReleaseWatchPartProps) {
  const byId = useQuery({
    queryKey: watchPickerKeys.release(releaseGroupId ?? ""),
    queryFn: () => watchPickerApi.release(releaseGroupId as UUID),
    select: (d) => d.summary,
    enabled: Boolean(releaseGroupId),
    retry: false,
  });
  const byAlbum = useQuery({
    queryKey: releaseKeys.forAlbum(albumId ?? ""),
    queryFn: () => watchReleaseApi.forAlbum(albumId as UUID),
    select: (d) => d.items[0] ?? null,
    enabled: !releaseGroupId && Boolean(albumId),
    retry: false,
  });
  const query = releaseGroupId ? byId : byAlbum;
  if (!releaseGroupId && !albumId) return null;
  if (query.isPending) return <ListSkeleton rows={1} />;
  if (query.isError) {
    if (isApiError(query.error) && query.error.code === "not_supported")
      return (
        <p className="text-sm text-muted-foreground" data-testid="release-reminder-unavailable">
          Release details aren’t available on this server yet, so reminders can’t be set here. You can set them from{" "}
          <Link href="/watch/upcoming" className="underline underline-offset-4">
            Upcoming releases
          </Link>
          .
        </p>
      );
    return <ErrorState error={query.error} title="Couldn’t load this release" onRetry={() => void query.refetch()} />;
  }
  if (!query.data)
    return (
      <p className="text-sm text-muted-foreground" data-testid="release-reminder-unmatched">
        This album isn’t matched to a release in the catalog, so there’s nothing to remind you of.
      </p>
    );
  return <ReleaseReminder release={query.data} />;
}

export const Reminder: ReleaseWatchPart = { available: true, heading: "Reminder", Component: ReminderPart };
