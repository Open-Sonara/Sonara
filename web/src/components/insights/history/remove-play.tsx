"use client";

/**
 * Sonara Insights (Phase 43), W1: taking one play out of the history. What would go is asked first (the server counts it,
 * with what was made from the play), and exactly that is confirmed: when it would be more by then, the question comes again.
 */
import { useMutation, useQuery } from "@tanstack/react-query";
import { toast } from "sonner";
import { AlertDialog, AlertDialogCancel, AlertDialogContent, AlertDialogDescription, AlertDialogFooter, AlertDialogHeader, AlertDialogTitle } from "@/components/ui/alert-dialog";
import { Button } from "@/components/ui/button";
import { ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { listeningApi } from "@/lib/insights/w1/api";
import { selectionOf } from "@/lib/insights/w1/history";
import { forgetAnswers } from "@/lib/insights/w1/offline";
import type { PlayedRecording } from "@/lib/insights/w1/types";
import { useOpener } from "@/components/ui/use-focus-return";
import { dayText, plays, playTime } from "@/lib/insights/w1/words";

export interface RemovePlayProps {
  play: PlayedRecording;
  zone: string;
  /** Closed without removing: the focus goes back to the button. */
  onClose: () => void;
  onRemoved: (play: PlayedRecording) => void;
  /** Where the focus goes when it closes; `preventDefault` keeps it from going back to the button. */
  onClosed?: (event: Event) => void;
}

/** More or less would go by now than was confirmed; another refusal (Sonara Vault's protection) has its own words. */
const isChanged = (error: unknown): boolean => isApiError(error) && error.status === 409 && error.details?.reason === "changed";

export function RemovePlay({ play, zone, onClose, onRemoved, onClosed }: RemovePlayProps) {
  const back = useOpener();
  const chosen = selectionOf(play);
  // Never an answer from before: what would go is counted when the question is asked.
  const preview = useQuery({ queryKey: ["insights", "remove-play", play.id], queryFn: ({ signal }) => listeningApi.previewRemoval(chosen, signal), staleTime: 0, gcTime: 0, retry: 1, refetchOnWindowFocus: false });
  const remove = useMutation({
    mutationFn: (count: number) => listeningApi.removePlays(chosen, count),
    onSuccess: (gone) => {
      void forgetAnswers(); // what was kept for reading offline has the play in it
      toast.success(gone.events === 1 ? "Play removed from your history." : `${plays(gone.events)} removed from your history.`);
      onRemoved(play);
    },
    onError: (error) => {
      if (isChanged(error)) void preview.refetch();
    },
  });
  const changed = isChanged(remove.error);
  const { data } = preview;
  const gone = data !== undefined && data.events === 0;
  const day = play.time_precision === "day";
  const also = data?.also.filter((a) => a.count !== 0) ?? [];
  return (
    <AlertDialog open onOpenChange={(open) => !open && !remove.isPending && onClose()}>
      <AlertDialogContent
        data-testid="remove-play"
        onCloseAutoFocus={(event) => {
          onClosed?.(event);
          if (!event.defaultPrevented) back(event);
        }}
      >
        <AlertDialogHeader>
          <AlertDialogTitle>Remove this play from your history?</AlertDialogTitle>
          <AlertDialogDescription className="break-words">
            <bdi>{play.title}</bdi> by <bdi>{play.artist ?? "an unknown artist"}</bdi>, {dayText(play.day)}
            {day ? "" : `, ${playTime(play, zone)}`}. This can’t be undone.
          </AlertDialogDescription>
        </AlertDialogHeader>
        {preview.isError ? (
          <ErrorState error={preview.error} title="Couldn’t look up what would go" onRetry={() => void preview.refetch()} />
        ) : !data ? (
          <LoadingRegion label="Looking up what would go">
            <ListSkeleton rows={2} />
          </LoadingRegion>
        ) : gone ? (
          <p className="text-sm">This play isn’t in your history any more.</p>
        ) : (
          <div className="grid gap-3 text-sm" data-testid="remove-play-preview">
            {data.events > 1 && <p>Your history has {data.events} plays of this recording {day ? "on that day" : "at that moment"}. All of them go.</p>}
            {also.length > 0 && (
              <div className="grid gap-1">
                <p className="text-xs text-muted-foreground">Also goes, or is made again without it</p>
                <ul className="grid gap-0.5">
                  {also.map((a) => (
                    <li key={a.code}>{a.text}</li>
                  ))}
                </ul>
              </div>
            )}
            {data.stays.length > 0 && (
              <div className="grid gap-1">
                <p className="text-xs text-muted-foreground">Stays</p>
                <ul className="grid gap-0.5 text-pretty">
                  {data.stays.map((s) => (
                    <li key={s.code}>{s.text}</li>
                  ))}
                </ul>
              </div>
            )}
            {(data.backups || data.downloaded_files) && (
              <div className="grid gap-1">
                <p className="text-xs text-muted-foreground">Copies</p>
                {data.backups && <p className="text-pretty">{data.backups}</p>}
                {data.downloaded_files && <p className="text-pretty">{data.downloaded_files}</p>}
              </div>
            )}
          </div>
        )}
        {remove.isError && (
          <p role="alert" className="text-sm text-destructive">
            {changed ? "Your history has changed since. Look at what would go now." : errorMessage(remove.error, "Couldn’t remove the play.")}
          </p>
        )}
        <AlertDialogFooter>
          <AlertDialogCancel disabled={remove.isPending}>{gone ? "Close" : "Keep it"}</AlertDialogCancel>
          {!gone && (
            <Button variant="destructive" disabled={!data || preview.isFetching || remove.isPending} onClick={() => data && remove.mutate(data.events)} data-testid="remove-play-confirm">
              {remove.isPending ? "Removing…" : data && data.events > 1 ? `Remove ${plays(data.events)}` : "Remove the play"}
            </Button>
          )}
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}
