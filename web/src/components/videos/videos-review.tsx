"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Clapperboard } from "lucide-react";
import { PageHeader } from "@/components/layout/page-header";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { videosApi } from "@/lib/api/endpoints";
import { VideoLinkRow } from "./track-videos";

/** Suggested videos waiting for a person, best first. */
export function VideosReview() {
  const queryClient = useQueryClient();
  const review = useQuery({ queryKey: ["videos", "review"], queryFn: videosApi.review });
  const refresh = () => void queryClient.invalidateQueries({ queryKey: ["videos"] });
  return (
    <div className="grid min-w-0 gap-5 pt-4">
      <PageHeader title="Videos to review" description="Suggestions that weren’t clearly official. Confirm the right ones; rejected suggestions don’t come back." className="pb-0" />
      {review.isPending ? (
        <ListSkeleton rows={3} />
      ) : review.isError ? (
        <ErrorState error={review.error} title="Couldn’t load the suggestions" onRetry={() => void review.refetch()} />
      ) : review.data.items.length === 0 ? (
        <EmptyState icon={Clapperboard} title="Nothing to review" description="Suggestions appear here after “Find videos” or automatic matching." />
      ) : (
        <ul className="grid gap-4" data-testid="videos-review">
          {review.data.items.map((item) => (
            <li key={item.track_id} className="grid min-w-0 gap-2 rounded-2xl border bg-card p-4">
              <h2 className="text-sm font-semibold break-words">{item.title}</h2>
              <ul className="grid gap-2">
                {item.videos.map((link) => (
                  <VideoLinkRow key={`${link.video.id}-${link.status}`} trackId={item.track_id} link={link} onChanged={refresh} />
                ))}
              </ul>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
