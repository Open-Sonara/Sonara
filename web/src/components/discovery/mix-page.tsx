"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, CalendarX2, ListPlus, Sparkles } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { toast } from "sonner";
import { CollectionActions } from "@/components/library/collection-actions";
import { TrackList } from "@/components/library/track-list";
import { Mosaic } from "@/components/player/artwork";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { EmptyState, ErrorState } from "@/components/ui/states";
import { recommendationsApi } from "@/lib/api/endpoints";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import { mosaicUrls, tzOffsetMinutes } from "@/lib/discovery/discovery";
import { formatLongDuration, totalDurationMs } from "@/lib/library/track-mapping";
import { invalidatePlaylist, useCanCreatePlaylists } from "@/lib/library/use-playlists";

export function MixPage({ id }: { id: string }) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const canCreate = useCanCreatePlaylists();
  const [tz] = useState(tzOffsetMinutes);
  const mix = useQuery({ queryKey: queryKeys.mix(id, tz), queryFn: () => recommendationsApi.mix(id, tz), retry: false });
  const save = useMutation({
    mutationFn: () => recommendationsApi.saveMix(id),
    onSuccess: (playlist) => {
      invalidatePlaylist(queryClient);
      toast.success(`Saved as “${playlist.name}”`);
      router.push(`/playlists/${playlist.id}`);
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t save the mix.")),
  });

  const back = (
    <Link href="/" className="inline-flex w-fit items-center gap-1 rounded-sm text-sm text-muted-foreground outline-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring">
      <ArrowLeft className="size-4" aria-hidden /> Home
    </Link>
  );
  if (mix.isPending) {
    return (
      <div className="grid gap-6 pt-6" aria-hidden>
        <Skeleton className="aspect-square w-48 rounded-xl" />
        <Skeleton className="h-64" />
      </div>
    );
  }
  if (mix.isError) {
    if (isApiError(mix.error) && mix.error.status === 404) {
      return (
        <div className="grid gap-4 pt-6">
          {back}
          <EmptyState
            icon={CalendarX2}
            title="This mix isn’t available today"
            description="Mixes are rebuilt every day from your listening. Today’s set is on your home page."
            action={
              <Button asChild variant="outline">
                <Link href="/">Go to Home</Link>
              </Button>
            }
          />
        </div>
      );
    }
    return <ErrorState className="mt-8" error={mix.error} title="Couldn’t load this mix" onRetry={() => void mix.refetch()} />;
  }
  const m = mix.data;
  const covers = mosaicUrls(m.tracks.map((t) => t.artwork_url));
  const context = { type: "mix", id: m.id };
  return (
    <div className="grid min-w-0 gap-6 pt-6">
      {back}
      <header className="grid gap-6">
        <div className="flex min-w-0 flex-col gap-6 sm:flex-row sm:items-end">
          {covers.length > 0 ? (
            <Mosaic urls={covers} className="aspect-square w-48 shadow-2xl sm:w-56" rounded="rounded-xl" size={512} />
          ) : (
            <div className="grid aspect-square w-48 place-items-center rounded-xl bg-muted text-muted-foreground sm:w-56" aria-hidden>
              <Sparkles className="size-1/4" strokeWidth={1.5} />
            </div>
          )}
          <div className="grid min-w-0 gap-2">
            <p className="text-xs font-semibold uppercase tracking-[0.1em] text-muted-foreground">Mix · today</p>
            <h1 className="break-words text-3xl font-semibold tracking-[-0.03em] md:text-5xl" data-testid="mix-title">
              {m.title}
            </h1>
            {m.subtitle && <p className="text-sm text-muted-foreground">{m.subtitle}</p>}
            <p className="text-sm text-muted-foreground">
              {m.tracks.length} track{m.tracks.length === 1 ? "" : "s"}
              {m.tracks.length > 0 && `, ${formatLongDuration(totalDurationMs(m.tracks))}`}
            </p>
          </div>
        </div>
        <CollectionActions
          tracks={m.tracks}
          context={context}
          label={m.title}
          addPayload={{ track_ids: m.tracks.map((t) => t.id) }}
          disabled={m.tracks.length === 0}
          extraButtons={
            canCreate ? (
              <Button variant="outline" className="h-11 rounded-full px-4" onClick={() => save.mutate()} disabled={save.isPending || m.tracks.length === 0}>
                <ListPlus aria-hidden /> {save.isPending ? "Saving…" : "Save as playlist"}
              </Button>
            ) : undefined
          }
        />
      </header>
      {m.tracks.length === 0 ? (
        <EmptyState icon={Sparkles} title="This mix is empty today" description="Play and like more music and it fills up." />
      ) : (
        <TrackList tracks={m.tracks} context={context} label="Mix tracks" showAlbum showArtwork numbering="index" />
      )}
    </div>
  );
}
