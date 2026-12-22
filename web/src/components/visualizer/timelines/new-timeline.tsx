"use client";

/**
 * Sonara Visualizer (Phase 44): making a timeline. From the list (choose a song), and `/visualizer/timelines/new?track=<id>`,
 * where a song's menu and the player lead ("Visualizer timeline"): it opens the one you have for that song, or makes one.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ListMusic, Plus } from "lucide-react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { toast } from "sonner";
import { Artwork } from "@/components/player/artwork";
import { Button } from "@/components/ui/button";
import { EmptyState, ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { tracksApi } from "@/lib/api/endpoints";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { formatDuration } from "@/lib/utils/format";
import { timelinesApi } from "@/lib/viz-app/timelines/api";
import { timelineHref, TIMELINES_HREF } from "@/lib/viz-app/timelines/links";
import { rememberSaved, timelineKeys } from "@/lib/viz-app/timelines/use-timelines";
import { useVizCapabilities } from "@/lib/viz-app/use-visualizer";
import { SongPickerDialog } from "./parts";

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

/** Makes an empty timeline for a song and opens it. */
function useMakeTimeline() {
  const router = useRouter();
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (trackId: string) => timelinesApi.create({ track_id: trackId }),
    onSuccess: (saved) => {
      rememberSaved(queryClient, saved.timeline);
      router.push(timelineHref(saved.timeline.id));
    },
    onError: (error) => {
      const limit = isApiError(error) && error.status === 409 && typeof error.details?.limit === "number" ? error.details.limit : null;
      toast.error(limit ? `You have ${limit} timelines, as many as this server allows. Delete one to make another.` : errorMessage(error, "Couldn’t make the timeline."));
    },
  });
}

export function NewTimelineDialog({ open, onOpenChange }: { open: boolean; onOpenChange: (open: boolean) => void }) {
  const make = useMakeTimeline();
  return (
    <SongPickerDialog
      open={open}
      onOpenChange={onOpenChange}
      title="Make a timeline"
      description="A timeline belongs to one recording of a song: its times fit only that one."
      confirm="Make the timeline"
      busy={make.isPending}
      onChoose={(song) => make.mutate(song.id)}
    />
  );
}

/** `/visualizer/timelines/new?track=<id>`. */
export function NewTimelineForTrack() {
  const trackId = useSearchParams().get("track") ?? "";
  const valid = UUID.test(trackId);
  const canEdit = useVizCapabilities().data?.can_edit;
  const make = useMakeTimeline();
  const track = useQuery({ queryKey: ["tracks", trackId], queryFn: () => tracksApi.get(trackId), enabled: valid, staleTime: 60_000, retry: false });
  const mine = useQuery({
    queryKey: timelineKeys.list({ track_id: trackId, origin: "mine" }),
    queryFn: () => timelinesApi.list({ track_id: trackId, origin: "mine", limit: 10 }),
    enabled: valid,
    staleTime: 10_000,
  });
  const heading = (
    <h2 id="viz-new-timeline-title" className="text-base font-semibold tracking-tight">
      A timeline for a song
    </h2>
  );
  if (!valid)
    return (
      <section aria-labelledby="viz-new-timeline-title" className="grid gap-4">
        {heading}
        <EmptyState icon={ListMusic} title="Which song?" description="Open a song’s menu and choose “Visualizer timeline”, or choose a song on the timelines page." action={<Button asChild variant="outline"><Link href={TIMELINES_HREF}>Go to the timelines</Link></Button>} />
      </section>
    );
  if (track.isPending || mine.isPending)
    return (
      <LoadingRegion label="Loading the song">
        <ListSkeleton rows={2} />
      </LoadingRegion>
    );
  if (!track.data)
    return (
      <section aria-labelledby="viz-new-timeline-title" className="grid gap-4">
        {heading}
        {isApiError(track.error) && track.error.status === 404 ? <EmptyState icon={ListMusic} title="This song isn’t there" description="It was deleted, or it isn’t available for your account." /> : <ErrorState error={track.error} title="Couldn’t load the song" onRetry={() => void track.refetch()} />}
      </section>
    );
  const song = track.data;
  const existing = mine.data?.items ?? [];
  return (
    <section aria-labelledby="viz-new-timeline-title" className="grid max-w-xl gap-4" data-testid="viz-new-timeline">
      {heading}
      <div className="flex items-center gap-3 rounded-xl border p-3">
        <Artwork src={song.artwork_url} size={128} className="size-14" />
        <div className="grid min-w-0">
          <p className="truncate font-medium">{song.title}</p>
          <p className="truncate text-sm text-muted-foreground">
            {song.artists.map((a) => a.name).join(", ")} · {formatDuration(song.duration_ms / 1000)}
          </p>
        </div>
      </div>
      {existing.length > 0 && (
        <div className="grid gap-2">
          <p className="text-sm">{existing.length === 1 ? "You have a timeline for this song:" : `You have ${existing.length} timelines for this song:`}</p>
          <ul className="grid gap-1">
            {existing.map((t) => (
              <li key={t.id}>
                <Button asChild variant="outline" className="w-full justify-start">
                  <Link href={timelineHref(t.id)}>Open “{t.name}”</Link>
                </Button>
              </li>
            ))}
          </ul>
        </div>
      )}
      {canEdit ? (
        <div className="grid gap-2">
          <p className="text-sm text-muted-foreground text-pretty">
            {existing.length ? "Or make another one. Only the newest of yours that is on plays with the song." : "It starts empty: add markers, and tracks that change the preset, the colors or a part of the picture."}
          </p>
          <Button className="justify-self-start" onClick={() => make.mutate(song.id)} disabled={make.isPending} data-testid="viz-new-timeline-make">
            <Plus aria-hidden /> {make.isPending ? "Making it…" : existing.length ? "Make another timeline" : "Make the timeline"}
          </Button>
        </div>
      ) : (
        canEdit === false && <p className="text-sm text-muted-foreground">Your account can look at timelines others share, but can’t make its own.</p>
      )}
    </section>
  );
}
