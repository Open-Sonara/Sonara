"use client";

import Link from "next/link";
import { MoreHorizontal, Pause, Play } from "lucide-react";
import { Fragment, useId, useMemo, useRef, useState, type KeyboardEvent, type MouseEvent, type ReactNode } from "react";
import { useCanEditMetadata } from "@/components/metadata/use-metadata-actions";
import { Artwork } from "@/components/player/artwork";
import { ListVersionBadge } from "@/components/versions/versions";
import { ContextMenu, ContextMenuContent, ContextMenuTrigger } from "@/components/ui/context-menu";
import { DropdownMenu, DropdownMenuContent, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import type { ApiTrack } from "@/lib/api/types";
import { playTracks } from "@/lib/library/play";
import { TRANSCODING_REQUIRED_MESSAGE, formatLabel, isPlayable, needsTranscoding } from "@/lib/library/track-mapping";
import type { PlaybackContext } from "@/lib/player/types";
import { formatDuration } from "@/lib/utils/format";
import { cn } from "@/lib/utils";
import { useOfflineStore } from "@/stores/offline-store";
import { NowPlayingBars } from "@/components/player/now-playing-bars";
import { selectCurrentEntry, usePlayerStore } from "@/stores/player-store";
import { ExplicitBadge } from "./explicit-badge";
import { LikeButton } from "./like-button";
import { contextKit, dropdownKit, type MenuKit } from "./menu-kit";
import { LONG_PRESS_MS, MenuSheet, sheetKit, useLongPress, usePhone } from "./menu-sheet";
import { TrackMenuItems } from "./track-menu";
import { AvailabilityBadge } from "@/components/storage/availability-badge";
import { availabilityMark } from "@/lib/storage/availability";
import { PlaySourceScope, usePlaySource } from "./play-source-scope";
import { SelectCheckbox, SelectionToolbar, useTrackSelection } from "./track-selection";

export function ArtistLinks({ artists, className }: { artists: { id: string; name: string }[]; className?: string }) {
  return (
    <span className={cn("truncate", className)}>
      {artists.map((artist, i) => (
        <Fragment key={artist.id}>
          {i > 0 && ", "}
          <Link
            href={`/artists/${artist.id}`}
            className="inline-block rounded-sm py-1 outline-none hover:text-foreground hover:underline focus-visible:ring-2 focus-visible:ring-ring"
            onClick={(e) => e.stopPropagation()}
            onDoubleClick={(e) => e.stopPropagation()}
          >
            {artist.name}
          </Link>
        </Fragment>
      ))}
    </span>
  );
}

export function UnplayableBadge() {
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <span tabIndex={0} className="shrink-0 rounded-full border px-1.5 py-px text-[0.625rem] font-medium uppercase tracking-wide text-muted-foreground outline-none focus-visible:ring-2 focus-visible:ring-ring">
          Transcoded
        </span>
      </TooltipTrigger>
      <TooltipContent>{TRANSCODING_REQUIRED_MESSAGE}</TooltipContent>
    </Tooltip>
  );
}

export interface TrackRowProps {
  track: ApiTrack;
  /** Number shown in the first column (track number or position). */
  number: number | string;
  onPlay: () => void;
  showAlbum?: boolean;
  showArtwork?: boolean;
  /** Extra items appended to the row's menus. */
  menuExtra?: (kit: MenuKit) => ReactNode;
  /** Leading controls (selection checkbox, drag handle). */
  leading?: ReactNode;
  selected?: boolean;
  className?: string;
  /** Additional props for the row element (drag and drop). */
  rowProps?: React.HTMLAttributes<HTMLDivElement> & { "data-index"?: number };
  trailingMeta?: ReactNode;
  /** A short line under the artists (why the track is in a list, what plays instead); it describes the row. */
  note?: ReactNode;
  /** Controls or a line under the note (votes in a Blend). Not part of the row's description; a double-click on it
   * doesn't play. */
  below?: ReactNode;
}

/** Controls inside a row (links, buttons, the checkbox): a tap on one of them is theirs, not the row's. */
const ROW_CONTROLS = "a, button, input, select, textarea, label, [role='button'], [role='checkbox'], [role='link']";

/**
 * One track row: double-click or Enter plays, right-click or the "More"
 * button opens the same actions menu. With touch, and on phones, one tap plays
 * (the track that's playing keeps playing instead of starting over), and the
 * menu is a bottom sheet on phones (the "More" button, or touch and hold).
 */
export function TrackRow({
  track,
  number,
  onPlay,
  showAlbum = false,
  showArtwork = false,
  menuExtra,
  leading,
  selected = false,
  className,
  rowProps,
  trailingMeta,
  note,
  below,
}: TrackRowProps) {
  const noteId = useId();
  const isCurrent = usePlayerStore((s) => selectCurrentEntry(s)?.track.id === track.id);
  const isPlaying = usePlayerStore((s) => s.isPlaying);
  const togglePlay = usePlayerStore((s) => s.togglePlay);
  const offlineBlocked = useOfflineStore((s) => !s.online && !s.sizes.has(track.id));
  const playable = isPlayable(track) && !offlineBlocked;
  // Phase 31: stored on a location that's unavailable, or archived. The row stays and can still be tried (the player
  // says why when it can't play), it's only dimmed.
  const mark = availabilityMark(track.availability);
  const phone = usePhone();
  const [sheet, setSheet] = useState(false);
  const longPress = useLongPress(() => setSheet(true), phone);
  // How the last press on the row began (touch, pen or mouse) and when: a touch and hold isn't a tap.
  const press = useRef<{ type: string; at: number } | null>(null);
  const { draggable: rowDraggable = true, ...restRowProps } = rowProps ?? {};
  const describedBy = note ? [restRowProps["aria-describedby"], noteId].filter(Boolean).join(" ") : restRowProps["aria-describedby"];
  // Touch has no double-click (a double tap zooms, or never arrives), and there's no hover to show the Play button.
  const tapPlays = () => phone || press.current?.type === "touch" || press.current?.type === "pen";

  const onClick = (event: MouseEvent<HTMLDivElement>) => {
    if (!tapPlays() || !playable) return;
    const target = event.target as Element;
    // Menus and tooltips the row opens are portals: their clicks reach the row through React, not the page.
    if (!event.currentTarget.contains(target)) return;
    const control = target.closest(ROW_CONTROLS);
    if (control && control !== event.currentTarget && event.currentTarget.contains(control)) return;
    if (press.current && event.timeStamp - press.current.at >= LONG_PRESS_MS) return;
    const player = usePlayerStore.getState();
    // The track playing now keeps playing. A paused one starts this list from it: it may be the same song left from
    // another list (a queue restored when Sonara opened), and the listener tapped it in this one.
    if (player.isPlaying && selectCurrentEntry(player)?.track.id === track.id) return;
    onPlay();
  };

  const onKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.target !== event.currentTarget) return;
    if (event.key === "Enter") {
      event.preventDefault();
      if (playable) onPlay();
    }
    rowProps?.onKeyDown?.(event);
  };

  return (
    <>
      <ContextMenu>
        <ContextMenuTrigger asChild disabled={phone}>
          <div
            onDragStart={(e) => {
              e.dataTransfer.setData("application/x-sonara-tracks", JSON.stringify([track.id]));
              e.dataTransfer.effectAllowed = "copy";
            }}
            {...restRowProps}
            // Drag onto a playlist in Your Library to add it (a playlist’s own reordering overrides this). Not on
            // phones, where a touch and hold opens the menu instead.
            draggable={!phone && rowDraggable !== false && rowDraggable !== "false"}
            {...longPress}
            onPointerDownCapture={(e) => {
              press.current = { type: e.pointerType, at: e.timeStamp };
            }}
            onClick={onClick}
            role="listitem"
            tabIndex={0}
            aria-label={`${track.title} by ${track.artists.map((a) => a.name).join(", ")}${offlineBlocked ? ", not available offline" : playable ? "" : ", needs transcoding"}${mark ? `, ${mark.label}` : ""}`}
            aria-describedby={describedBy}
            data-availability={mark?.kind}
            aria-current={isCurrent ? "true" : undefined}
            data-selected={selected || undefined}
            data-testid="track-row"
            onDoubleClick={() => !tapPlays() && playable && onPlay()}
            onKeyDown={onKeyDown}
            className={cn(
              // touch-manipulation: no double-tap zoom on the row, so a tap is answered at once.
              "group grid min-w-0 touch-manipulation items-center gap-3 rounded-lg px-2 py-1.5 outline-none transition-colors duration-150",
              "grid-cols-[auto_2rem_minmax(0,1fr)_auto] md:grid-cols-[auto_2rem_minmax(0,1.5fr)_minmax(0,1fr)_auto]",
              !showAlbum && "md:grid-cols-[auto_2rem_minmax(0,1fr)_auto]",
              "hover:bg-accent/60 focus-visible:bg-accent/60 focus-visible:ring-2 focus-visible:ring-ring",
              selected && "bg-brand/10 hover:bg-brand/15",
              (!playable || mark?.dim) && "text-muted-foreground",
              className,
              restRowProps.className,
            )}
          >
            <div className="flex items-center">{leading}</div>
            {/* The number, or the current track's bars (moving while it plays). Hovering the row, or reaching it with the
                keyboard, shows Play (Pause on the track that's playing). Only keyboard focus counts: after a click the
                row keeps focus, which used to leave the Play button showing. */}
            <div className="relative grid size-8 place-items-center">
              <span
                data-row-number
                className={cn(
                  "font-mono text-xs tabular-nums text-muted-foreground",
                  playable && "group-hover:invisible group-focus-visible:invisible group-has-[:focus-visible]:invisible",
                  isCurrent && "invisible",
                )}
              >
                {number}
              </span>
              {isCurrent && (
                <NowPlayingBars
                  playing={isPlaying}
                  className={cn("absolute text-brand", playable && "group-hover:invisible group-focus-visible:invisible group-has-[:focus-visible]:invisible", !isPlaying && "opacity-60")}
                />
              )}
              {playable && (
                <button
                  type="button"
                  onClick={(e) => {
                    e.stopPropagation();
                    if (isCurrent) togglePlay();
                    else onPlay();
                  }}
                  aria-label={isCurrent && isPlaying ? `Pause ${track.title}` : `Play ${track.title}`}
                  tabIndex={-1}
                  className="absolute inset-0 hidden place-items-center rounded-md text-foreground outline-none group-hover:grid group-focus-visible:grid group-has-[:focus-visible]:grid"
                >
                  {isCurrent && isPlaying ? <Pause className="size-4" fill="currentColor" aria-hidden /> : <Play className="size-4" fill="currentColor" aria-hidden />}
                </button>
              )}
            </div>
            <div className="flex min-w-0 items-center gap-3">
              {showArtwork && <Artwork src={track.artwork_url} size={64} className={cn("size-10", leading && "max-sm:hidden", mark?.dim && "opacity-50")} sizes="40px" dataAttrs={{ "data-row-artwork": "" }} />}
              <div className="min-w-0">
                <div className="flex min-w-0 items-center gap-2">
                  <span className={cn("truncate text-sm font-medium", isCurrent && "text-brand-text", !playable && "opacity-70")}>{track.title}</span>
                  {track.explicit && <ExplicitBadge />}
                  <ListVersionBadge types={track.version_types} />
                  {needsTranscoding(track) && <UnplayableBadge />}
                  <AvailabilityBadge availability={track.availability} />
                </div>
                {phone ? (
                  // On a phone the names aren't links: a tap anywhere on the row plays it ("Go to artist" is in the menu).
                  <span className="block truncate text-xs text-muted-foreground">{track.artists.map((a) => a.name).join(", ")}</span>
                ) : (
                  <ArtistLinks artists={track.artists} className="block text-xs text-muted-foreground" />
                )}
                {note && (
                  <div id={noteId} className="mt-0.5 min-w-0 text-xs text-muted-foreground" data-row-note>
                    {note}
                  </div>
                )}
                {below && (
                  <div className="mt-1 min-w-0" data-row-below onDoubleClick={(e) => e.stopPropagation()}>
                    {below}
                  </div>
                )}
              </div>
            </div>
            {showAlbum && (
              <div className="hidden min-w-0 md:block">
                {track.album ? (
                  <Link
                    href={`/albums/${track.album.id}`}
                    className="block truncate rounded-sm text-sm text-muted-foreground outline-none hover:text-foreground hover:underline focus-visible:ring-2 focus-visible:ring-ring"
                    onClick={(e) => e.stopPropagation()}
                    onDoubleClick={(e) => e.stopPropagation()}
                  >
                    {track.album.title}
                  </Link>
                ) : (
                  <span className="text-sm text-muted-foreground">—</span>
                )}
              </div>
            )}
            <div className="flex items-center gap-1">
              {trailingMeta}
              <span className="hidden w-24 truncate text-right font-mono text-[0.7rem] text-muted-foreground lg:inline-block" title={formatLabel(track.format)}>
                {formatLabel(track.format)}
              </span>
              <LikeButton trackId={track.id} initial={track.liked ?? false} title={track.title} className="opacity-100 md:opacity-0 md:group-hover:opacity-100 md:group-focus-visible:opacity-100 md:group-has-[:focus-visible]:opacity-100 md:aria-pressed:opacity-100 md:pointer-coarse:opacity-100" />
              <span className="w-11 text-right font-mono text-xs tabular-nums text-muted-foreground">{formatDuration(track.duration_ms / 1000)}</span>
              {phone ? (
                <button
                  type="button"
                  aria-label={`More actions for ${track.title}`}
                  aria-haspopup="dialog"
                  onClick={(e) => {
                    e.stopPropagation();
                    setSheet(true);
                  }}
                  onDoubleClick={(e) => e.stopPropagation()}
                  className="grid size-8 place-items-center rounded-full text-muted-foreground outline-none hover:bg-accent hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring"
                >
                  <MoreHorizontal className="size-4" aria-hidden />
                </button>
              ) : (
                <DropdownMenu>
                  <DropdownMenuTrigger asChild>
                    <button
                      type="button"
                      aria-label={`More actions for ${track.title}`}
                      onDoubleClick={(e) => e.stopPropagation()}
                      className="grid size-8 place-items-center rounded-full text-muted-foreground outline-none hover:bg-accent hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring data-[state=open]:bg-accent"
                    >
                      <MoreHorizontal className="size-4" aria-hidden />
                    </button>
                  </DropdownMenuTrigger>
                  <DropdownMenuContent align="end" className="w-56">
                    <TrackMenuItems kit={dropdownKit} track={track} extra={menuExtra?.(dropdownKit)} />
                  </DropdownMenuContent>
                </DropdownMenu>
              )}
            </div>
          </div>
        </ContextMenuTrigger>
        <ContextMenuContent className="w-56">
          <TrackMenuItems kit={contextKit} track={track} extra={menuExtra?.(contextKit)} />
        </ContextMenuContent>
      </ContextMenu>
      {/* Outside the row, so taps in the sheet don't reach the row's play and drag handlers. */}
      {phone && (
        <MenuSheet open={sheet} onOpenChange={setSheet} title={track.title} description={track.artists.map((a) => a.name).join(", ")} testId="track-sheet">
          <TrackMenuItems kit={sheetKit} track={track} extra={menuExtra?.(sheetKit)} />
        </MenuSheet>
      )}
    </>
  );
}

/**
 * A simple (non-virtualised) list of track rows that plays within `context`.
 * Metadata editors can select rows for bulk actions.
 */
export function TrackList({
  tracks,
  context,
  label,
  showAlbum = false,
  showArtwork = false,
  numbering = "track",
  className,
  selectable = true,
}: {
  tracks: ApiTrack[];
  context: PlaybackContext;
  label: string;
  showAlbum?: boolean;
  showArtwork?: boolean;
  numbering?: "track" | "index";
  className?: string;
  selectable?: boolean;
}) {
  const canEdit = useCanEditMetadata();
  const order = useMemo(() => tracks.map((t) => t.id), [tracks]);
  const selection = useTrackSelection(order);
  const enabled = selectable && canEdit;
  const playSource = usePlaySource();
  return (
    <PlaySourceScope context={context}>
      <div className="grid min-w-0 gap-2">
        {enabled && <SelectionToolbar selection={selection} tracks={tracks} total={tracks.length} />}
        <div role="list" aria-label={label} className={cn("grid min-w-0 gap-0.5", className)}>
          {tracks.map((track, index) => (
            <TrackRow
              key={`${track.id}-${index}`}
              track={track}
              number={numbering === "track" ? (track.track_number ?? index + 1) : index + 1}
              onPlay={() => playTracks(tracks, index, { context, source: playSource(context) })}
              showAlbum={showAlbum}
              showArtwork={showArtwork}
              selected={enabled && selection.isSelected(track.id)}
              leading={enabled ? <SelectCheckbox selection={selection} id={track.id} label={track.title} /> : undefined}
            />
          ))}
        </div>
      </div>
    </PlaySourceScope>
  );
}
