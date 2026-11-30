"use client";

import { useQuery } from "@tanstack/react-query";
import { ArrowDownToLine, AudioLines, Mic2, PanelRight, SlidersHorizontal, X } from "lucide-react";
import { useRouter } from "next/navigation";
import { useEffect, useRef, useState, type CSSProperties } from "react";
import { sendRemoteCommand, useDisplayedTrack, useRemoteDevice, useRemotePosition, useRemoteState } from "@/components/connect/use-remote";
import { ChangeLyricsButton, LyricsPreviewBar, useLyricsPreview } from "@/components/lyrics/lyrics-change";
import { LyricsSyncEditor } from "@/components/lyrics/lyrics-sync-editor";
import { useCanEditMetadata } from "@/components/metadata/use-metadata-actions";
import { LyricsDisplayFields } from "@/components/settings/lyrics-display-fields";
import { Button } from "@/components/ui/button";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { Skeleton } from "@/components/ui/skeleton";
import { EmptyState } from "@/components/ui/states";
import { tracksApi } from "@/lib/api/endpoints";
import type { Lyrics } from "@/lib/api/types";
import { artworkUrl } from "@/lib/library/track-mapping";
import { activeLineIndex, lyricsView, seekTimeForLine } from "@/lib/player/lyrics";
import { LYRICS_SIZES, artworkColor, hexToRgb, readableColors, type LyricsPrefs, type Rgb } from "@/lib/player/lyrics-display";
import { queryKeys } from "@/lib/api/query-keys";
import { cn } from "@/lib/utils";
import { usePlayerStore } from "@/stores/player-store";
import { useUiStore } from "@/stores/ui-store";
import { LyricLineText, useLyricsClock } from "./lyric-line-text";
import { LyricsPanel } from "./lyrics-panel";
import { useLyricsPrefs } from "./use-lyrics-prefs";

const SAMPLE = 24;

/** A colour sampled from the artwork (null while it loads, or when it can't be read). */
function useArtworkColor(src: string | null): Rgb | null {
  const [sampled, setSampled] = useState<{ src: string; rgb: Rgb } | null>(null);
  useEffect(() => {
    if (!src) return;
    let cancelled = false;
    const img = new Image();
    img.decoding = "async";
    img.onload = () => {
      if (cancelled) return;
      try {
        const canvas = document.createElement("canvas");
        canvas.width = canvas.height = SAMPLE;
        const ctx = canvas.getContext("2d", { willReadFrequently: true });
        if (!ctx) return;
        ctx.drawImage(img, 0, 0, SAMPLE, SAMPLE);
        setSampled({ src, rgb: artworkColor(ctx.getImageData(0, 0, SAMPLE, SAMPLE).data) });
      } catch {
        // An unreadable image leaves the theme's background.
      }
    };
    img.src = src;
    return () => {
      cancelled = true;
    };
  }, [src]);
  return src && sampled?.src === src ? sampled.rgb : null;
}

/** The view's colours for the listener's choice: null keeps the theme's. */
function useViewColors(prefs: LyricsPrefs, artwork: string | null): { background: string; text: "light" | "dark" } | null {
  const sampled = useArtworkColor(prefs.background === "artwork" ? artwork : null);
  if (prefs.background === "custom") return readableColors(hexToRgb(prefs.color));
  if (prefs.background === "artwork" && sampled) return readableColors(sampled);
  return null;
}

function PageLines({ lyrics, prefs }: { lyrics: Lyrics; prefs: LyricsPrefs }) {
  const localTime = usePlayerStore((s) => s.currentTime);
  const localPlaying = usePlayerStore((s) => s.isPlaying);
  const localSeek = usePlayerStore((s) => s.seek);
  const remote = useRemoteDevice();
  const remotePosition = useRemotePosition();
  const remoteState = useRemoteState();
  const currentTime = remote ? remotePosition : localTime;
  const playing = remote ? Boolean(remoteState?.playing) : localPlaying;
  const seek = remote ? (seconds: number) => sendRemoteCommand("seek", Math.max(0, Math.round(seconds * 1000))) : localSeek;
  const listRef = useRef<HTMLOListElement>(null);
  const resumeTimer = useRef<number | null>(null);
  const [paused, setPaused] = useState(false);
  const active = activeLineIndex(lyrics.lines, currentTime * 1000, lyrics.offset_ms);
  useLyricsClock(listRef, currentTime, playing, lyrics.offset_ms, prefs.word_highlight && (lyrics.word_synced || prefs.estimate_words));
  const following = prefs.auto_scroll && !paused;

  const scrollToActive = (index: number) => {
    const el = listRef.current?.querySelector<HTMLElement>(`[data-line="${index}"]`);
    el?.scrollIntoView({ block: "center", behavior: window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
  };

  useEffect(() => {
    if (following && active >= 0) scrollToActive(active);
  }, [active, following]);
  useEffect(() => () => (resumeTimer.current !== null ? window.clearTimeout(resumeTimer.current) : undefined), []);

  const pauseFollowing = () => {
    if (!prefs.auto_scroll) return;
    setPaused(true);
    if (resumeTimer.current !== null) window.clearTimeout(resumeTimer.current);
    resumeTimer.current = window.setTimeout(() => setPaused(false), 4000);
  };
  const size = LYRICS_SIZES.find((s) => s.value === prefs.size)?.className ?? LYRICS_SIZES[2].className;

  return (
    <>
      <ol
        ref={listRef}
        className={cn("grid gap-2 py-[30vh]", prefs.align === "center" && "text-center")}
        aria-label="Synced lyrics"
        onWheel={pauseFollowing}
        onTouchMove={pauseFollowing}
        onKeyDown={pauseFollowing}
        data-testid="lyrics-page-lines"
      >
        {lyrics.lines.map((line, i) => (
          <li key={`${line.time_ms}-${i}`}>
            <button
              type="button"
              data-line={i}
              aria-current={i === active ? "true" : undefined}
              onClick={() => seek(seekTimeForLine(line, lyrics.offset_ms))}
              className={cn(
                "w-full rounded-lg py-1 font-bold leading-tight tracking-tight text-pretty outline-none transition-opacity duration-300 focus-visible:ring-2 focus-visible:ring-current motion-reduce:transition-none",
                prefs.align === "center" ? "text-center" : "text-left",
                size,
                i === active ? "opacity-100" : i < active && prefs.dim_past ? "opacity-35 hover:opacity-80" : "opacity-60 hover:opacity-90",
              )}
            >
              <LyricLineText line={line} nextMs={lyrics.lines[i + 1]?.time_ms ?? null} active={i === active} prefs={prefs} />
            </button>
          </li>
        ))}
      </ol>
      {active >= 0 && !following && (
        <Button
          variant="secondary"
          className="sticky bottom-4 left-1/2 z-10 -translate-x-1/2 rounded-full shadow-md"
          onClick={() => {
            setPaused(false);
            scrollToActive(active);
          }}
        >
          <ArrowDownToLine aria-hidden /> Current line
        </Button>
      )}
    </>
  );
}

/**
 * The full lyrics view: the current track's lyrics large, in the main area (the sidebar and the side panel stay).
 * Background, size, alignment, dimming and following are the listener's choices (preferences.lyrics).
 */
export function LyricsPage() {
  const router = useRouter();
  const { prefs } = useLyricsPrefs();
  const { track, remote } = useDisplayedTrack();
  const canEdit = useCanEditMetadata();
  const [syncing, setSyncing] = useState(false);
  const openPanel = useUiStore((s) => s.openRightPanel);
  const trackId = track?.id ?? "";
  const previewing = useLyricsPreview(trackId);
  const lyrics = useQuery({ queryKey: queryKeys.lyrics(trackId), queryFn: () => tracksApi.lyrics(trackId), enabled: Boolean(trackId) });
  const colors = useViewColors(prefs, artworkUrl(track?.artwork_url, 64));
  const view = lyrics.data ? lyricsView(lyrics.data, false) : null;

  const close = () => (window.history.length > 1 ? router.back() : router.push("/"));
  const style: CSSProperties | undefined = colors ? { backgroundColor: colors.background, color: colors.text === "light" ? "#ffffff" : "#111111" } : undefined;

  return (
    <div
      className={cn("relative -mx-4 -mb-10 -mt-2 min-h-[calc(100dvh-9rem)] rounded-2xl px-6 pb-8 transition-colors duration-500 motion-reduce:transition-none md:-mx-8 md:px-12", !colors && "bg-card text-foreground")}
      style={style}
      data-testid="lyrics-page"
      data-background={colors ? "custom" : "theme"}
    >
      <div className={cn("sticky top-0 z-10 -mx-2 flex items-center gap-2 rounded-t-2xl px-2 py-3", !colors && "bg-card")} style={colors ? { backgroundColor: colors.background } : undefined}>
        <div className="min-w-0 flex-1">
          <h1 className="truncate text-sm font-semibold">{track ? track.title : "Lyrics"}</h1>
          {track && <p className="truncate text-xs opacity-75">{track.artists.map((a) => a.name).join(", ")}</p>}
        </div>
        {canEdit && track && !previewing && (
          <ChangeLyricsButton
            iconOnly
            className="hover:bg-current/10"
            target={{ trackId, title: `${track.title} · ${track.artists.map((a) => a.name).join(", ")}` }}
            hasLyrics={view === "synced" || view === "plain" || view === "instrumental"}
          />
        )}
        {canEdit && !remote && track && !previewing && (view === "synced" || view === "plain") && (
          <Button variant="ghost" size="icon" aria-label="Sync these lyrics" title="Sync these lyrics" className="hover:bg-current/10" onClick={() => setSyncing(true)}>
            <AudioLines aria-hidden />
          </Button>
        )}
        <Popover>
          <PopoverTrigger asChild>
            <Button variant="ghost" size="icon" aria-label="Customize the lyrics view" className="hover:bg-current/10">
              <SlidersHorizontal aria-hidden />
            </Button>
          </PopoverTrigger>
          <PopoverContent align="end" className="w-[min(92vw,22rem)]">
            <LyricsDisplayFields compact />
          </PopoverContent>
        </Popover>
        <Button
          variant="ghost"
          size="icon"
          aria-label="Show lyrics in the side panel"
          className="hover:bg-current/10"
          onClick={() => {
            openPanel("lyrics");
            close();
          }}
        >
          <PanelRight aria-hidden />
        </Button>
        <Button variant="ghost" size="icon" aria-label="Close the lyrics view" className="hover:bg-current/10" onClick={close}>
          <X aria-hidden />
        </Button>
      </div>

      {previewing && (
        <div className={cn("sticky top-[3.75rem] z-10 -mx-2 px-2 pb-2", !colors && "bg-card")} style={colors ? { backgroundColor: colors.background } : undefined}>
          <LyricsPreviewBar preview={previewing.preview} className="static text-foreground" />
        </div>
      )}
      {!track ? (
        <EmptyState icon={Mic2} title="Nothing playing" description="Play something and its lyrics show here." />
      ) : previewing ? (
        previewing.lyrics.synced && previewing.lyrics.lines.length > 0 ? (
          <PageLines key={`preview-${previewing.preview.candidate.id}`} lyrics={previewing.lyrics} prefs={prefs} />
        ) : (
          <p
            className={cn("whitespace-pre-line py-12 font-bold leading-snug tracking-tight", LYRICS_SIZES.find((s) => s.value === prefs.size)?.className, prefs.align === "center" && "text-center")}
            data-testid="lyrics-page-plain"
          >
            {previewing.lyrics.plain ?? "These say the track has no lyrics."}
          </p>
        )
      ) : lyrics.isPending ? (
        <div className="grid gap-4 py-16">
          {[0, 1, 2, 3].map((i) => (
            <Skeleton key={i} className="h-10 w-3/4 bg-current/10" />
          ))}
        </div>
      ) : view === "synced" && lyrics.data ? (
        <PageLines key={trackId} lyrics={lyrics.data} prefs={prefs} />
      ) : view === "plain" && lyrics.data ? (
        <p
          className={cn("whitespace-pre-line py-12 font-bold leading-snug tracking-tight", LYRICS_SIZES.find((s) => s.value === prefs.size)?.className, prefs.align === "center" && "text-center")}
          data-testid="lyrics-page-plain"
        >
          {lyrics.data.plain}
        </p>
      ) : (
        // Looking up, instrumental, nothing found…: the panel's messages and tools.
        <div className="mx-auto max-w-md rounded-2xl bg-background p-4 text-foreground">
          <LyricsPanel />
        </div>
      )}
      {syncing && track && (
        <LyricsSyncEditor
          key={trackId}
          trackId={trackId}
          trackTitle={`${track.title} · ${track.artists.map((a) => a.name).join(", ")}`}
          lyrics={lyrics.data}
          open
          onOpenChange={setSyncing}
        />
      )}
    </div>
  );
}
