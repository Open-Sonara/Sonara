"use client";

import { Loader2, Play } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { usePlayAlbum } from "@/components/library/cards";
import { ArtistLinks } from "@/components/library/track-list";
import { Artwork } from "@/components/player/artwork";
import type { SearchResults } from "@/lib/api/types";
import { playTracks } from "@/lib/library/play";
import { topResultOf } from "@/lib/search/top-result";

/** The search's best match (named exactly what was typed, or what you play most), as a large card. */
export function TopResult({ data }: { data: SearchResults }) {
  const top = topResultOf(data);
  const playAlbum = usePlayAlbum();
  const [busy, setBusy] = useState(false);
  if (!top) return null;
  const title = top.kind === "track" ? top.track.title : top.kind === "album" ? top.album.title : top.artist.name;
  const href = top.kind === "track" ? `/tracks/${top.track.id}` : top.kind === "album" ? `/albums/${top.album.id}` : `/artists/${top.artist.id}`;
  const artwork = top.kind === "track" ? top.track.artwork_url : top.kind === "album" ? top.album.artwork_url : top.artist.artwork_url;
  const play = async () => {
    if (top.kind === "track") {
      playTracks([top.track], 0, { context: { type: "search", id: null } });
    } else if (top.kind === "album") {
      setBusy(true);
      await playAlbum(top.album.id);
      setBusy(false);
    }
  };
  return (
    <section aria-labelledby="top-result-title" className="grid min-w-0 gap-3" data-testid="top-result" data-kind={top.kind}>
      <h2 id="top-result-title" className="text-lg font-semibold tracking-tight">
        Top result
      </h2>
      <article className="group relative grid min-w-0 max-w-xl gap-4 rounded-2xl border bg-card p-5 transition-colors hover:bg-accent/40">
        <Artwork src={artwork} size={256} className="size-24 shadow-md" rounded={top.kind === "artist" ? "rounded-full" : "rounded-lg"} sizes="96px" />
        <div className="grid min-w-0 gap-1">
          <Link
            href={href}
            className="line-clamp-2 rounded-sm text-2xl font-bold tracking-tight outline-none after:absolute after:inset-0 hover:underline focus-visible:ring-2 focus-visible:ring-ring sm:text-3xl"
          >
            {title}
          </Link>
          <p className="flex min-w-0 items-center gap-1 text-sm text-muted-foreground">
            {top.kind === "track" ? (
              <>
                <span className="shrink-0">Song ·</span>
                <ArtistLinks artists={top.track.artists} className="relative z-10" />
              </>
            ) : top.kind === "album" ? (
              <span className="truncate">Album{top.album.artist ? ` · ${top.album.artist.name}` : ""}</span>
            ) : (
              <span>Artist</span>
            )}
          </p>
        </div>
        {top.kind !== "artist" && (
          <button
            type="button"
            aria-label={`Play ${title}`}
            disabled={busy}
            onClick={() => void play()}
            className="absolute bottom-5 right-5 z-10 grid size-12 place-items-center rounded-full bg-brand text-brand-foreground opacity-0 shadow-lg outline-none transition-[opacity,transform] duration-200 hover:scale-105 focus-visible:opacity-100 focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background group-hover:opacity-100 max-md:opacity-100 pointer-coarse:opacity-100"
          >
            {busy ? <Loader2 className="size-5 animate-spin" aria-hidden /> : <Play className="size-5 fill-current" aria-hidden />}
          </button>
        )}
      </article>
    </section>
  );
}
