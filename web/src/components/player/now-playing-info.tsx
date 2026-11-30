"use client";

import Link from "next/link";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { ArtistLinks } from "@/components/library/track-list";
import { ExplicitBadge } from "@/components/library/explicit-badge";
import { artistNames } from "@/lib/player/types";
import { cn } from "@/lib/utils";
import { useDisplayedTrack } from "@/components/connect/use-remote";
import { useDeviceWords } from "@/lib/desktop/use-device-words";
import { usePlayerStore } from "@/stores/player-store";
import { Artwork } from "./artwork";

/** Artwork + title + artists for the current entry, or the empty state. */
export function NowPlayingInfo({
  className,
  artworkClassName,
  linked = true,
  meta,
}: {
  className?: string;
  artworkClassName?: string;
  /** Render title/artists as links (off inside another interactive element). */
  linked?: boolean;
  /** A third line under the artists (the player bar: the stream quality and modules' player.extra content). */
  meta?: ReactNode;
}) {
  const { track, remote } = useDisplayedTrack();
  const localStatus = usePlayerStore((s) => s.status);
  const error = usePlayerStore((s) => s.error);
  const status = remote ? "ready" : localStatus;
  const words = useDeviceWords();

  if (!track) {
    return (
      <div className={cn("flex min-w-0 items-center gap-3", className)}>
        <Artwork src={null} className={cn("size-12", artworkClassName)} dataAttrs={{ "data-player-art": "" }} />
        <div className="min-w-0">
          <p className="truncate text-sm font-medium">{remote ? `Nothing playing on ${remote.name}` : "Nothing playing"}</p>
          <p className="truncate text-xs text-muted-foreground">
            {remote ? `Start something here, or pick ${words.where} in the device menu.` : "Pick an album, playlist or track to start listening."}
          </p>
        </div>
      </div>
    );
  }

  return (
    <div className={cn("flex min-w-0 items-center gap-3", className)} data-testid="now-playing">
      <Artwork src={track.artwork_url} size={128} className={cn("size-12", artworkClassName)} sizes="48px" dataAttrs={{ "data-player-art": "" }} />
      <div className="min-w-0">
        <div className="flex min-w-0 items-center gap-1.5">
          {linked && track.album ? (
            <Link
              href={`/albums/${track.album.id}`}
              className="block min-w-0 truncate rounded-sm py-0.5 text-sm font-medium outline-none hover:underline focus-visible:ring-2 focus-visible:ring-ring"
              title={track.title}
            >
              {track.title}
            </Link>
          ) : (
            <p className="min-w-0 truncate text-sm font-medium" title={track.title}>
              {track.title}
            </p>
          )}
          {track.explicit && <ExplicitBadge />}
        </div>
        {status === "error" && error ? (
          <p className="truncate text-xs text-destructive" title={error} role="status">
            {error}
          </p>
        ) : linked ? (
          <ArtistLinks artists={track.artists} className="block text-xs text-muted-foreground" />
        ) : (
          <p className="truncate text-xs text-muted-foreground">{artistNames(track)}</p>
        )}
        {meta}
      </div>
    </div>
  );
}

/**
 * Announces track changes to screen readers ("Now playing: Title by Artist"), politely, and not on
 * page load. Mounted once in the app shell.
 */
export function NowPlayingAnnouncer() {
  const { track } = useDisplayedTrack();
  const [message, setMessage] = useState("");
  const first = useRef(true);
  const id = track?.id ?? null;
  useEffect(() => {
    if (first.current) {
      first.current = false;
      return;
    }
    if (!track) return;
    const text = `Now playing: ${track.title} by ${artistNames(track)}`;
    queueMicrotask(() => setMessage(text));
    // eslint-disable-next-line react-hooks/exhaustive-deps -- announce on track changes only
  }, [id]);
  return (
    <p className="sr-only" aria-live="polite" aria-atomic="true" data-testid="now-playing-announcer">
      {message}
    </p>
  );
}
