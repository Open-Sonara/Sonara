"use client";

/**
 * Sonara Visualizer (Phase 44), editor: what the preview shows besides the preset: the song that plays (title, cover,
 * lyrics) or, with the sample signal, a title that says so; the theme's fonts; and the preset's pictures. Read only:
 * nothing here touches the player.
 */
import { useQuery } from "@tanstack/react-query";
import { useEffect, useMemo, useState } from "react";
import { useLyricsPrefs } from "@/components/player/use-lyrics-prefs";
import { API_BASE } from "@/lib/api/client";
import { tracksApi } from "@/lib/api/endpoints";
import { queryKeys } from "@/lib/api/query-keys";
import type { Stage } from "@/lib/visualizer/render/stage";
import type { StageMedia } from "@/lib/visualizer/render/types";
import type { Asset } from "@/lib/visualizer/scene/types";
import { stageFonts, stageLyrics } from "@/lib/viz-app/media";
import { coverColors, paletteInputs, themeColors } from "@/lib/viz-app/palette";
import { selectCurrentEntry, usePlayerStore } from "@/stores/player-store";

const SAMPLE_TRACK: NonNullable<StageMedia["track"]> = { id: "sample", title: "Sample signal", artist: "Not your music", album: null, durationS: 64 };

async function decode(url: string): Promise<HTMLImageElement | null> {
  const image = new Image();
  image.decoding = "async";
  image.src = url;
  try {
    await image.decode();
    return image;
  } catch {
    return null;
  }
}

/** Loads a picture of the preset: one inside its file, or one of the person's on this server. */
export function imageLoader(assets: readonly Asset[]): StageMedia["image"] {
  return async (ref: string) => {
    const id = ref.replace(/^asset:/, "");
    const inside = assets.find((a) => a.id === id);
    try {
      if (inside) {
        const blob = await (await fetch(`data:${inside.mime};base64,${inside.data}`)).blob();
        return await createImageBitmap(blob, { premultiplyAlpha: "premultiply" });
      }
      if (!/^[a-zA-Z0-9_-]{1,64}$/.test(id)) return null;
      const answer = await fetch(`${API_BASE}/visualizer/images/${encodeURIComponent(id)}`, { credentials: "same-origin" });
      if (!answer.ok) return null;
      return await createImageBitmap(await answer.blob(), { premultiplyAlpha: "premultiply" });
    } catch {
      return null;
    }
  };
}

export function usePreviewMedia(signal: "song" | "sample", assets: readonly Asset[]): Partial<StageMedia> {
  const track = usePlayerStore((s) => selectCurrentEntry(s)?.track ?? null);
  const { prefs } = useLyricsPrefs();
  const song = signal === "song" ? track : null;
  const lyrics = useQuery({ queryKey: queryKeys.lyrics(song?.id ?? ""), queryFn: () => tracksApi.lyrics(song!.id), enabled: Boolean(song), staleTime: 5 * 60_000, retry: false });
  const [artwork, setArtwork] = useState<{ url: string; image: HTMLImageElement | null } | null>(null);
  const [fonts, setFonts] = useState<StageMedia["fonts"] | null>(null);
  const url = song?.artwork_url ?? null;

  useEffect(() => {
    let gone = false;
    void stageFonts().then((f) => !gone && setFonts(f));
    return () => {
      gone = true;
    };
  }, []);

  useEffect(() => {
    if (!url) return;
    let gone = false;
    void decode(url).then((image) => !gone && setArtwork({ url, image }));
    return () => {
      gone = true;
    };
  }, [url]);

  const image = useMemo(() => imageLoader(assets), [assets]);

  return useMemo(() => {
    const cover = url && artwork?.url === url ? artwork.image : null;
    const media: Partial<StageMedia> = {
      track: song
        ? { id: song.id, title: song.title, artist: song.artists.map((a) => a.name).join(", "), album: song.album?.title ?? null, durationS: (song.duration_ms ?? 0) / 1000 }
        : signal === "sample"
          ? SAMPLE_TRACK
          : null,
      next: null,
      artwork: cover,
      artworkUrl: cover ? url : null,
      lyrics: song && lyrics.data ? stageLyrics(lyrics.data, prefs) : null,
      video: null,
      insets: { top: 0, right: 0, bottom: 0, left: 0 },
      image,
    };
    if (fonts) media.fonts = fonts;
    return media;
  }, [song, signal, url, artwork, lyrics.data, prefs, fonts, image]);
}

/** What a palette that follows the song can take in the preview: the cover on screen, the song, the theme. */
export function usePreviewPalette(stage: Stage | null, media: Partial<StageMedia>): void {
  const track = media.track && media.track.id !== SAMPLE_TRACK.id ? media.track : null;
  const cover = media.artwork ?? null;
  useEffect(() => {
    stage?.setPaletteInputs(paletteInputs({ track: track ? { id: track.id } : null, pixels: cover ? coverColors(cover) : null, theme: themeColors() }));
  }, [stage, track, cover]);
}
