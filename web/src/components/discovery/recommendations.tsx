"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { RefreshCw, Sparkles } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { CARD_GRID } from "@/components/library/cards";
import { TrackList } from "@/components/library/track-list";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { recommendationsApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { HomeSection } from "@/lib/api/types";
import { tzOffsetMinutes } from "@/lib/discovery/discovery";
import { useShown } from "@/lib/insights/use-shown";
import { ScrollRow } from "@/components/ui/scroll-row";
import { MixCard } from "./mix-card";

/** Today's recommendations for this listener and time zone. */
export function useHomeRecommendations(enabled = true) {
  const [tz] = useState(tzOffsetMinutes);
  const queryClient = useQueryClient();
  const query = useQuery({ queryKey: queryKeys.home(tz), queryFn: () => recommendationsApi.home(tz), enabled, staleTime: 5 * 60_000 });
  const refresh = useMutation({
    mutationFn: () => recommendationsApi.home(tz, true),
    onSuccess: (data) => {
      queryClient.setQueryData(queryKeys.home(tz), data);
      void queryClient.invalidateQueries({ queryKey: ["recommendations", "mix"] });
      toast.success("Recommendations rebuilt");
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t refresh recommendations.")),
  });
  return { query, refresh, tz };
}

export function RefreshRecommendations({ refresh }: { refresh: ReturnType<typeof useHomeRecommendations>["refresh"] }) {
  return (
    <Button variant="ghost" size="sm" onClick={() => refresh.mutate()} disabled={refresh.isPending}>
      <RefreshCw className={refresh.isPending ? "animate-spin" : undefined} aria-hidden /> {refresh.isPending ? "Refreshing…" : "Refresh"}
    </Button>
  );
}

function Shelf({ section }: { section: HomeSection }) {
  // the tracks under the mixes; each mix says for itself that it was on the screen
  const tracks = useShown("mix", section.tracks.length > 0 ? section.id : null, section.tracks);
  return (
    <section aria-labelledby={`shelf-${section.id}`} className="grid min-w-0 gap-3" data-testid="home-section">
      <div className="grid gap-0.5">
        <h2 id={`shelf-${section.id}`} className="text-lg font-semibold tracking-tight">
          {section.title}
        </h2>
        {section.subtitle && <p className="text-sm text-muted-foreground">{section.subtitle}</p>}
      </div>
      {section.mixes.length > 0 && (
        <ScrollRow label={`${section.title} mixes`} buttonsAt="top-18 sm:top-22">
          {section.mixes.map((mix) => (
            <li key={mix.id} className="w-36 shrink-0 snap-start sm:w-44">
              <MixCard mix={mix} />
            </li>
          ))}
        </ScrollRow>
      )}
      {section.tracks.length > 0 && (
        <div ref={tracks} className="min-w-0">
          <TrackList tracks={section.tracks.slice(0, 5)} context={{ type: "mix", id: section.id }} label={`${section.title} tracks`} showArtwork showAlbum numbering="index" selectable={false} />
        </div>
      )}
    </section>
  );
}

function ColdStartNote() {
  return (
    <div className="flex items-start gap-3 rounded-2xl border bg-card p-4 text-sm" data-testid="cold-start">
      <Sparkles className="mt-0.5 size-4 shrink-0 text-brand-text" aria-hidden />
      <p className="text-pretty">
        <span className="font-medium">Start here.</span> <span className="text-muted-foreground">A varied first look at your library, led by what others on this server play. Recommendations get more personal as you listen, like and rate.</span>
      </p>
    </div>
  );
}

/** Home shelves: horizontal rows of mixes, with each section's first tracks. */
export function HomeShelves() {
  const { query, refresh } = useHomeRecommendations();
  if (query.isPending) {
    return (
      <div className="grid gap-6" aria-hidden>
        {Array.from({ length: 2 }, (_, i) => (
          <div key={i} className="grid gap-3">
            <Skeleton className="h-6 w-40" />
            <div className="flex min-w-0 gap-4 overflow-hidden">
              {Array.from({ length: 4 }, (_, j) => (
                <Skeleton key={j} className="aspect-square w-36 shrink-0 rounded-lg sm:w-44" />
              ))}
            </div>
          </div>
        ))}
      </div>
    );
  }
  if (query.isError) return <ErrorState error={query.error} title="Couldn’t load your recommendations" onRetry={() => void query.refetch()} />;
  const { sections, cold_start } = query.data;
  return (
    <div className="grid min-w-0 gap-8" data-testid="home-recommendations">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-sm text-muted-foreground">{cold_start ? "Picked to get you started" : "Made for you today"}</p>
        <RefreshRecommendations refresh={refresh} />
      </div>
      {cold_start && <ColdStartNote />}
      {sections.length === 0 ? (
        <p className="text-sm text-muted-foreground">Nothing to recommend yet. Play some music and come back.</p>
      ) : (
        sections.map((section) => <Shelf key={section.id} section={section} />)
      )}
    </div>
  );
}

/** Discover: every mix of the day in one grid, grouped by section. */
export function DiscoverGrid() {
  const { query, refresh } = useHomeRecommendations();
  return (
    <div className="grid min-w-0 gap-8">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="max-w-2xl text-sm text-muted-foreground text-pretty">
          Mixes built every day from your plays, likes and ratings, the genres and moods you return to, and how tracks sound. Everything comes from your own library.
        </p>
        <RefreshRecommendations refresh={refresh} />
      </div>
      {query.isPending ? (
        <Skeleton className="h-64" />
      ) : query.isError ? (
        <ErrorState error={query.error} title="Couldn’t load your mixes" onRetry={() => void query.refetch()} />
      ) : (
        <>
          {query.data.cold_start && <ColdStartNote />}
          {query.data.sections
            .filter((s) => s.mixes.length > 0)
            .map((s) => (
              <section key={s.id} aria-labelledby={`discover-${s.id}`} className="grid min-w-0 gap-3">
                <h2 id={`discover-${s.id}`} className="text-lg font-semibold tracking-tight">
                  {s.title}
                </h2>
                <div className={CARD_GRID} role="list">
                  {s.mixes.map((mix) => (
                    <div role="listitem" key={mix.id} className="min-w-0">
                      <MixCard mix={mix} />
                    </div>
                  ))}
                </div>
              </section>
            ))}
        </>
      )}
    </div>
  );
}
