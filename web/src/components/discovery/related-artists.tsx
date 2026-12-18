"use client";

import { useQuery } from "@tanstack/react-query";
import { Mic2 } from "lucide-react";
import Link from "next/link";
import { Artwork } from "@/components/player/artwork";
import { ScrollRow } from "@/components/ui/scroll-row";
import { artistsApi } from "@/lib/api/endpoints";
import { queryKeys } from "@/lib/api/query-keys";
import { useShown } from "@/lib/insights/use-shown";
import { relatedArtistHref } from "@/lib/library/play-source";

/** "Fans also like": related artists from the library, with why they're related. */
export function RelatedArtists({ artistId }: { artistId: string }) {
  const related = useQuery({ queryKey: queryKeys.related(artistId), queryFn: () => artistsApi.related(artistId), staleTime: 5 * 60_000 });
  const shown = useShown("related", `artist:${artistId}`, related.data);
  if (!related.data || related.data.items.length === 0) return null;
  return (
    <section ref={shown} aria-labelledby="related-title" className="grid min-w-0 gap-3" data-testid="related-artists">
      <h2 id="related-title" className="text-lg font-semibold tracking-tight">
        Fans also like
      </h2>
      <ScrollRow label="Related artists" buttonsAt="top-16 sm:top-18">
        {related.data.items.map((artist) => (
          <li key={artist.id} className="relative grid w-32 shrink-0 snap-start content-start justify-items-center gap-2 text-center sm:w-36">
            {artist.artwork_url ? (
              <Artwork src={artist.artwork_url} size={256} className="aspect-square w-full" rounded="rounded-full" sizes="144px" />
            ) : (
              <div className="grid aspect-square w-full place-items-center rounded-full bg-muted text-muted-foreground" aria-hidden>
                <Mic2 className="size-1/3" strokeWidth={1.5} />
              </div>
            )}
            <Link
              href={relatedArtistHref(artist.id, artistId)}
              className="max-w-full truncate rounded-sm text-sm font-medium outline-none after:absolute after:inset-0 hover:underline focus-visible:ring-2 focus-visible:ring-ring"
            >
              {artist.name}
            </Link>
            {artist.reasons.length > 0 && <span className="line-clamp-2 text-[0.7rem] text-muted-foreground">{artist.reasons.join(" · ")}</span>}
          </li>
        ))}
      </ScrollRow>
    </section>
  );
}
