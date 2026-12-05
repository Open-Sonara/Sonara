"use client";

/**
 * Sonara Watch (Phase 37), WN: the person's release reminders, soonest first (waiting, sent, skipped), each with its
 * release and when it's due; cancel one at a time.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { BellRing } from "lucide-react";
import Link from "next/link";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage } from "@/lib/api/errors";
import { watchKeys } from "@/lib/watch/api";
import { expectedText, notifyApi, notifyKeys, REMINDER_STATE_LABELS, type ReminderView, reminderText } from "@/lib/watch/notify";
import { ArtistName } from "./common";

function ReminderRow({ reminder, onCancel, busy }: { reminder: ReminderView; onCancel: (r: ReminderView) => void; busy: boolean }) {
  const release = reminder.release;
  const tone = reminder.state === "pending" ? "good" : "neutral";
  return (
    <li className="grid gap-2 px-4 py-3 sm:flex sm:flex-wrap sm:items-center sm:justify-between" data-testid="watch-reminder" data-state={reminder.state}>
      <div className="grid min-w-0 gap-0.5">
        {release ? (
          <Link href={`/watch/releases/${release.release_group_id}`} className="truncate font-medium underline-offset-4 hover:underline focus-visible:underline">
            {release.title}
          </Link>
        ) : (
          <p className="truncate font-medium">A release</p>
        )}
        <p className="text-xs text-muted-foreground">
          {release && <ArtistName release={release} />}
          {release && ` · ${expectedText(release)}`}
        </p>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-sm tabular-nums">{reminderText(reminder)}</span>
        <ToneBadge tone={tone}>{REMINDER_STATE_LABELS[reminder.state]}</ToneBadge>
        {reminder.state === "pending" && (
          <Button variant="outline" size="sm" className="h-8" disabled={busy} onClick={() => onCancel(reminder)} aria-label={`Cancel the reminder for ${release?.title ?? "this release"}, ${reminderText(reminder)}`}>
            Cancel
          </Button>
        )}
      </div>
    </li>
  );
}

export function YourReminders() {
  const queryClient = useQueryClient();
  const list = useQuery({ queryKey: notifyKeys.reminders(), queryFn: () => notifyApi.reminders() });
  const cancel = useMutation({
    mutationFn: (r: ReminderView) => notifyApi.cancelReminder(r.id),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: watchKeys.reminders });
      toast.success("Reminder cancelled.");
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t cancel the reminder.")),
  });
  if (list.isPending) return <ListSkeleton rows={3} />;
  if (list.isError) return <ErrorState error={list.error} title="Couldn’t load your reminders" onRetry={() => void list.refetch()} />;
  const items = list.data.items;
  if (items.length === 0)
    return (
      <EmptyState
        icon={BellRing}
        title="No reminders"
        description="Choose “Remind me” on an upcoming release, or follow an artist with a release on the way: Sonara reminds you on the days you chose."
      />
    );
  return (
    <ul className="divide-y rounded-2xl border bg-card" aria-label="Your reminders" data-testid="watch-reminders">
      {items.map((r) => (
        <ReminderRow key={r.id} reminder={r} onCancel={(x) => cancel.mutate(x)} busy={cancel.isPending} />
      ))}
    </ul>
  );
}
