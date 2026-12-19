"use client";

import { Play, Sparkles } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { toast } from "sonner";
import { Mosaic } from "@/components/player/artwork";
import { recommendationsApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import type { MixSummary } from "@/lib/api/types";
import { mosaicUrls, tzOffsetMinutes } from "@/lib/discovery/discovery";
import { useShown } from "@/lib/insights/use-shown";
import { playTracks } from "@/lib/library/play";
import { cn } from "@/lib/utils";

/** A mix: 2×2 cover mosaic (or one cover), title and subtitle; the play button starts it straight away. */
export function MixCard({ mix, className }: { mix: MixSummary; className?: string }) {
  const [busy, setBusy] = useState(false);
  const covers = mosaicUrls(mix.artwork_urls);
  const shown = useShown("mix", mix.id, mix);
  const play = async () => {
    setBusy(true);
    try {
      const full = await recommendationsApi.mix(mix.id, tzOffsetMinutes());
      playTracks(full.tracks, 0, { context: { type: "mix", id: mix.id } });
    } catch (error) {
      toast.error(errorMessage(error, "Couldn’t play this mix."));
    } finally {
      setBusy(false);
    }
  };
  return (
    <article ref={shown} className={cn("group relative grid min-w-0 content-start gap-2", className)} data-testid="mix-card">
      <div className="relative">
        {covers.length > 0 ? (
          <Mosaic urls={covers} className="aspect-square w-full" rounded="rounded-lg" />
        ) : (
          <div className="grid aspect-square w-full place-items-center rounded-lg bg-muted text-muted-foreground" aria-hidden>
            <Sparkles className="size-1/4" strokeWidth={1.5} />
          </div>
        )}
        <button
          type="button"
          onClick={() => void play()}
          disabled={busy}
          aria-label={`Play ${mix.title}`}
          className="absolute bottom-2 right-2 z-10 grid size-10 place-items-center rounded-full bg-brand text-brand-foreground opacity-100 shadow-lg outline-none transition-opacity duration-150 focus-visible:ring-2 focus-visible:ring-ring md:opacity-0 md:group-hover:opacity-100 md:group-focus-within:opacity-100 md:pointer-coarse:opacity-100"
        >
          <Play className="size-4" fill="currentColor" aria-hidden />
        </button>
      </div>
      <div className="grid min-w-0 gap-0.5">
        <Link
          href={`/mixes/${encodeURIComponent(mix.id)}`}
          className="truncate rounded-sm text-sm font-medium outline-none after:absolute after:inset-0 after:content-[''] hover:underline focus-visible:ring-2 focus-visible:ring-ring"
        >
          {mix.title}
        </Link>
        <span className="line-clamp-2 text-xs text-muted-foreground">
          {mix.subtitle ? `${mix.subtitle} · ` : ""}
          {mix.track_count} track{mix.track_count === 1 ? "" : "s"}
        </span>
      </div>
    </article>
  );
}
