"use client";

import Link from "next/link";
import { useInfiniteQuery, useQueryClient } from "@tanstack/react-query";
import { Clock3, EyeOff, Trash2 } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { LoadMore } from "@/components/library/cards";
import { TrackRow } from "@/components/library/track-list";
import { PageHeader } from "@/components/layout/page-header";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { historyApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { playTracks } from "@/lib/library/play";
import { importedTitle } from "@/lib/migration/history";
import { forgetAnswers } from "@/lib/insights/w1/offline";
import { forgetWaitingPlays } from "@/lib/player/play-reporting";
import { formatDate, formatRelativeTime } from "@/lib/utils/format";
import { PrivacyNote } from "@/components/vault/recovery/privacy-note";

const PAGE = 100;

export default function RecentlyPlayedPage() {
  const user = useCurrentUser();
  const queryClient = useQueryClient();
  const [confirming, setConfirming] = useState(false);
  const history = useInfiniteQuery({
    queryKey: queryKeys.history,
    queryFn: ({ pageParam }) => historyApi.list({ limit: PAGE, cursor: pageParam }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
  });
  const items = history.data?.pages.flatMap((p) => p.items) ?? [];
  const tracks = items.map((i) => i.track);

  return (
    <div className="grid min-w-0 gap-4 pt-4">
      <PageHeader
        title="Recently played"
        description="Plays count once you’ve listened for 30 seconds or half the track."
        actions={
          items.length > 0 ? (
            <Button variant="outline" onClick={() => setConfirming(true)}>
              <Trash2 aria-hidden /> Clear history
            </Button>
          ) : undefined
        }
      />
      {!user.history_enabled && (
        <div className="flex items-start gap-2.5 rounded-xl bg-muted/60 p-3 text-sm text-muted-foreground">
          <EyeOff className="mt-0.5 size-4 shrink-0" aria-hidden />
          <p>
            History collection is off, so new plays aren’t recorded. You can turn it on in{" "}
            <Link href="/settings/privacy" className="font-medium text-foreground underline-offset-4 hover:underline">
              Privacy settings
            </Link>
            .
          </p>
        </div>
      )}
      {history.isPending ? (
        <ListSkeleton rows={6} />
      ) : history.isError ? (
        <ErrorState error={history.error} title="Couldn’t load your history" onRetry={() => void history.refetch()} />
      ) : items.length === 0 ? (
        <EmptyState icon={Clock3} title="Nothing played yet" description="Tracks you listen to show up here, newest first." />
      ) : (
        <>
          <div role="list" aria-label="Recently played tracks" className="grid min-w-0 gap-0.5">
            {items.map((item, index) => (
              <TrackRow
                key={`${item.track.id}-${item.played_at}`}
                track={item.track}
                number={index + 1}
                showAlbum
                showArtwork
                onPlay={() => playTracks(tracks, index, { context: { type: "history", id: null } })}
                trailingMeta={
                  <>
                    {item.imported && (
                      <span className="hidden rounded-full border px-2 py-0.5 text-[0.7rem] text-muted-foreground md:inline" title={importedTitle(item)} data-testid="history-imported">
                        Imported
                      </span>
                    )}
                    <span className="hidden w-28 text-right text-xs text-muted-foreground sm:inline" title={item.played_at}>
                      {item.time_precision === "day" ? formatDate(item.played_at) : formatRelativeTime(item.played_at)}
                    </span>
                  </>
                }
              />
            ))}
          </div>
          <LoadMore hasMore={Boolean(history.hasNextPage)} loading={history.isFetchingNextPage} onLoad={() => void history.fetchNextPage()} />
        </>
      )}
      <ConfirmDialog
        open={confirming}
        onOpenChange={setConfirming}
        title="Clear your listening history?"
        description={
          <>
            This deletes every recorded play and the statistics built from them. It can’t be undone.
            <PrivacyNote kind="history_deletion" />
          </>
        }
        confirmLabel="Clear history"
        destructive
        onConfirm={async () => {
          try {
            await historyApi.clear();
            await forgetWaitingPlays();
            await forgetAnswers();
            await queryClient.invalidateQueries({ queryKey: queryKeys.history });
            void queryClient.invalidateQueries({ queryKey: queryKeys.statsAll });
            toast.success("Listening history cleared");
          } catch (error) {
            toast.error(errorMessage(error, "Couldn’t clear your history."));
            throw error;
          }
        }}
      />
    </div>
  );
}
