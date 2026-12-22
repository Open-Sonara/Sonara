"use client";

/**
 * Sonara Visualizer (Phase 44): small parts the timeline pages share: the song a timeline is for, what to know about it,
 * choosing a song, and the sentence about a song that changed length.
 */
import { useQuery } from "@tanstack/react-query";
import { Search } from "lucide-react";
import { useId, useState } from "react";
import { Artwork } from "@/components/player/artwork";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { ToneBadge } from "@/components/ui/tone-badge";
import { searchApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import type { ApiTrack } from "@/lib/api/types";
import { cn } from "@/lib/utils";
import { formatDuration } from "@/lib/utils/format";
import { useDebouncedValue } from "@/lib/utils/use-debounced-value";
import type { TimelineCandidate, TimelineSong, VizTimeline } from "@/lib/viz-app/timelines/api";

/** "3 seconds longer", "a second shorter". */
export function lengthChange(offMs: number): string {
  const seconds = Math.round(Math.abs(offMs) / 100) / 10;
  const amount = seconds === 1 ? "a second" : `${seconds.toLocaleString("en-US")} seconds`;
  return `${amount} ${offMs > 0 ? "longer" : "shorter"}`;
}

/** Why a timeline needs a look before it plays by itself. */
export function checkReason(timeline: Pick<VizTimeline, "needs_check" | "off_ms">): string | null {
  if (!timeline.needs_check) return null;
  if (timeline.off_ms) return `The song is ${lengthChange(timeline.off_ms)} now than when this timeline was made.`;
  return "It was only probably made for this recording of the song.";
}

export function songLine(song: Pick<TimelineSong, "title" | "artist"> | null, recording?: VizTimeline["recording"]): string {
  const title = song?.title || recording?.title || "Unknown song";
  const artist = song?.artist || recording?.artist;
  return artist ? `${title} · ${artist}` : title;
}

/** What to know about a timeline at a glance. */
export function TimelineBadges({ timeline }: { timeline: VizTimeline }) {
  return (
    <>
      {!timeline.mine && <ToneBadge tone="neutral">{timeline.shared_by ? `Shared by ${timeline.shared_by}` : "Shared"}</ToneBadge>}
      {timeline.mine && timeline.visibility === "server" && <ToneBadge tone="neutral">Shared</ToneBadge>}
      {timeline.track_state === "unavailable" && <ToneBadge tone="warning">Song not available</ToneBadge>}
      {timeline.track_state === "none" && <ToneBadge tone="warning">No song</ToneBadge>}
      {timeline.track_state === "linked" && timeline.needs_check && <ToneBadge tone="warning">Check the timing</ToneBadge>}
      {timeline.flashing === "strong" && <ToneBadge tone="bad">Strong flashing</ToneBadge>}
      {timeline.flashing === "mild" && <ToneBadge tone="neutral">Some flashing</ToneBadge>}
    </>
  );
}

function SongRow({ song, note, selected, onSelect }: { song: Pick<TimelineSong, "title" | "artist" | "artwork_url"> & { duration_ms: number | null }; note?: string | null; selected: boolean; onSelect: () => void }) {
  return (
    <button
      type="button"
      onClick={onSelect}
      aria-pressed={selected}
      className={cn(
        "flex w-full min-w-0 items-center gap-3 rounded-lg px-2 py-1.5 text-left outline-none hover:bg-muted focus-visible:ring-2 focus-visible:ring-ring",
        selected && "bg-accent",
      )}
      data-testid="viz-song-option"
    >
      <Artwork src={song.artwork_url} size={64} className="size-10" />
      <span className="grid min-w-0 flex-1">
        <span className="truncate text-sm font-medium">{song.title}</span>
        <span className="truncate text-xs text-muted-foreground">
          {song.artist}
          {song.duration_ms ? ` · ${formatDuration(song.duration_ms / 1000)}` : ""}
          {note ? ` · ${note}` : ""}
        </span>
      </span>
    </button>
  );
}

const PROBLEMS: Record<NonNullable<TimelineCandidate["problem"]>, string> = {
  version: "another version of the song",
  edit: "another edit, more than 10 seconds off",
  mastering: "maybe another mastering",
  length: "a little longer or shorter",
  title: "a similar title",
  unknown: "the file says too little to be sure",
};

export interface ChosenSong {
  id: string;
  title: string;
  artist: string;
  duration_ms: number | null;
}

/**
 * Choose a song: search the library, or take one of the candidates the server found for a file. `confirm` says what
 * happens ("Make the timeline", "Link to this song").
 */
export function SongPickerDialog({
  open,
  onOpenChange,
  title,
  description,
  confirm,
  candidates = [],
  busy = false,
  onChoose,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  title: string;
  description: string;
  confirm: string;
  candidates?: TimelineCandidate[];
  busy?: boolean;
  onChoose: (song: ChosenSong) => void;
}) {
  const [q, setQ] = useState("");
  const [chosen, setChosen] = useState<ChosenSong | null>(null);
  const query = useDebouncedValue(q.trim(), 300);
  const inputId = useId();
  const found = useQuery({
    queryKey: ["visualizer", "timelines", "song-search", query],
    queryFn: ({ signal }) => searchApi.search(query, 20, signal),
    enabled: open && query.length > 0,
    staleTime: 30_000,
  });
  const tracks: ApiTrack[] = found.data?.tracks ?? [];
  const pick = (song: ChosenSong) => setChosen((c) => (c?.id === song.id ? null : song));
  const fromTrack = (t: ApiTrack): ChosenSong => ({ id: t.id, title: t.title, artist: t.artists.map((a) => a.name).join(", "), duration_ms: t.duration_ms });
  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        if (busy) return;
        if (!next) {
          setQ("");
          setChosen(null);
        }
        onOpenChange(next);
      }}
    >
      <DialogContent className="sm:max-w-lg" data-testid="viz-song-picker">
        <DialogHeader>
          <DialogTitle>{title}</DialogTitle>
          <DialogDescription>{description}</DialogDescription>
        </DialogHeader>
        {candidates.length > 0 && (
          <section aria-labelledby={`${inputId}-c`} className="grid gap-1">
            <h3 id={`${inputId}-c`} className="text-xs font-medium text-muted-foreground">
              Songs that could be it
            </h3>
            <ul className="grid gap-0.5">
              {candidates.map((c) => {
                const song = { id: c.track.id, title: c.track.title, artist: c.track.artist, duration_ms: c.track.duration_ms };
                return (
                  <li key={c.track.id}>
                    <SongRow song={c.track} note={c.problem ? PROBLEMS[c.problem] : "the same recording"} selected={chosen?.id === song.id} onSelect={() => pick(song)} />
                  </li>
                );
              })}
            </ul>
          </section>
        )}
        <div className="grid gap-1.5">
          <label htmlFor={inputId} className="text-sm font-medium">
            Find a song
          </label>
          <div className="relative">
            <Search aria-hidden className="pointer-events-none absolute top-1/2 left-2.5 size-4 -translate-y-1/2 text-muted-foreground" />
            <Input id={inputId} value={q} onChange={(e) => setQ(e.target.value)} placeholder="Title or artist" className="pl-8" autoComplete="off" data-testid="viz-song-search" />
          </div>
        </div>
        <div className="max-h-72 min-h-16 overflow-y-auto" aria-live="polite">
          {query.length === 0 ? null : found.isPending ? (
            <p className="px-2 text-sm text-muted-foreground">Looking…</p>
          ) : found.isError ? (
            <p className="px-2 text-sm text-destructive">{errorMessage(found.error, "Couldn’t search the library.")}</p>
          ) : tracks.length === 0 ? (
            <p className="px-2 text-sm text-muted-foreground">No song matches “{query}”.</p>
          ) : (
            <ul className="grid gap-0.5" aria-label="Songs found">
              {tracks.map((t) => (
                <li key={t.id}>
                  <SongRow
                    song={{ title: t.title, artist: t.artists.map((a) => a.name).join(", "), artwork_url: t.artwork_url, duration_ms: t.duration_ms }}
                    selected={chosen?.id === t.id}
                    onSelect={() => pick(fromTrack(t))}
                  />
                </li>
              ))}
            </ul>
          )}
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)} disabled={busy}>
            Cancel
          </Button>
          <Button onClick={() => chosen && onChoose(chosen)} disabled={!chosen || busy} data-testid="viz-song-confirm">
            {busy ? "Working…" : confirm}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
