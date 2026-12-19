"use client";

/** Sonara Insights (Phase 43): albums with how much of them was heard to the end, ever. */
import { useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import type { Period } from "@/lib/insights/types";
import { oneHref } from "@/lib/insights/w2/links";
import type { HeardAlbum } from "@/lib/insights/w2/types";
import { HEARD, heardText, plural } from "@/lib/insights/w2/words";
import { Ends, MusicList, type MusicRow } from "../w2/parts";

const FIRST = 10;

export function albumRow(album: HeardAlbum, period: Period | null): MusicRow {
  return {
    key: album.id ?? album.label,
    title: album.label,
    detail: album.detail ? <bdi>{album.detail}</bdi> : undefined,
    image: album.image,
    href: album.id ? oneHref("album", album.id, period) : null,
    value: (
      <Ends>
        <span className="font-medium text-foreground">{HEARD[album.state]}</span>
        {album.state !== "untouched" && <span>{plural(album.plays, "play")}</span>}
      </Ends>
    ),
    note: album.state === "partly" || album.state === "unknown" ? `${heardText(album)}.` : undefined,
  };
}

export function HeardAlbums({ albums, label, period, testId }: { albums: readonly HeardAlbum[]; label: string; period: Period | null; testId?: string }) {
  const [shown, setShown] = useState(FIRST);
  const place = useRef<HTMLDivElement>(null);
  const showAll = () => {
    setShown(albums.length);
    // The button goes away: reading goes on with the first one that came.
    requestAnimationFrame(() => place.current?.querySelectorAll("li")[FIRST]?.querySelector<HTMLElement>("a")?.focus());
  };
  return (
    <div ref={place} className="grid min-w-0 gap-2">
      <MusicList label={label} rows={albums.slice(0, shown).map((a) => albumRow(a, period))} testId={testId} />
      {albums.length > shown && (
        <Button variant="outline" size="sm" className="w-fit" onClick={showAll}>
          Show all {albums.length}
        </Button>
      )}
    </div>
  );
}
