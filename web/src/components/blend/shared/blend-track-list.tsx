"use client";

/**
 * Sonara Blend (Phase 42): a list of a Blend's tracks in the API's order. Tracks the person can play are the library's
 * own `TrackRow`s (the same row, menus, keyboard, touch and selection as every track list); playing one plays the
 * list's playable tracks from it in the Blend's context (`{ type: "blend", id }`), so plays count for the Blend. Tracks
 * they can't play keep their place as rows without any way to play them: title, artist, album and why. When the API
 * plays another recording in place of the Blend's own (`substitute`), the row says so.
 *
 * Every row carries the reason as its note, with the badges **Added** (`section: "curated"`), **Pinned**, **Proposed**
 * (the caller says which) and **New** (came with the current playlist). Two slots per row: `feedback` (under the
 * note, not part of the row's description: votes, "counts with the next update") and `trailing` (before the row's own
 * controls). What the person's library restrictions hide is counted under the list, never shown.
 */
import { Fragment, useId, useMemo, useState, type HTMLAttributes, type ReactNode } from "react";
import type { MenuKit } from "@/components/library/menu-kit";
import { TrackRow } from "@/components/library/track-list";
import { SelectCheckbox, SelectionToolbar, useTrackSelection } from "@/components/library/track-selection";
import { useCanEditMetadata } from "@/components/metadata/use-metadata-actions";
import { Button } from "@/components/ui/button";
import { ToneBadge } from "@/components/ui/tone-badge";
import { blendContext, hiddenText, isPlayableItem, skippedText, substituteNote, unplayableReason, type BlendTrackItem } from "@/lib/blend/items";
import type { BlendItem } from "@/lib/blend/types";
import { playTracks } from "@/lib/library/play";
import { cn } from "@/lib/utils";

export interface BlendTrackListProps<T extends BlendItem = BlendItem> {
  items: readonly T[];
  /** The list's accessible name ("Playlist", "Added by people"). */
  label: string;
  /** The Blend: the playback context of every row. */
  blendId: string;
  /** What a row plays through (default `items`): pass the whole playlist when `items` is one of its sections. */
  playScope?: readonly BlendItem[];
  /** "Proposed" on the rows it's true for (suggestions and tracks whose vote is open). */
  proposed?: (item: T) => boolean;
  /** The reason line (default: the API's `reason.text`); `false`: none. */
  reason?: false | ((item: T) => ReactNode);
  /** Under each row's note: votes and what they do. Not part of the row's description. */
  feedback?: (item: T) => ReactNode;
  /** At the end of each row, before its own controls. */
  trailing?: (item: T) => ReactNode;
  /** More rows for a playable track's menus. */
  menuExtra?: (item: T, kit: MenuKit) => ReactNode;
  /** More attributes and handlers for each row's element, playable or not (reordering: `draggable`, `onDragStart`,
   * `onKeyDown`, a `data-*` to find the row again). A playable row's own handlers (Enter plays) run first. */
  rowProps?: (item: T, index: number) => HTMLAttributes<HTMLDivElement>;
  /** The first row's number (default 1), e.g. to go on after the section above. */
  numberFrom?: number;
  /** Mark tracks that came with the current playlist "New" (default true). */
  markNew?: boolean;
  showAlbum?: boolean;
  showArtwork?: boolean;
  /** Checkbox selection for metadata editors, as in `TrackList` (default true). */
  selectable?: boolean;
  /** Rows shown at first and added by "Show more" (default 200). */
  limit?: number;
  /** The answer's `hidden`: tracks the person's restrictions hide. */
  hidden?: number;
  /** The answer's `skipped`: tracks they can't play, left out where the Blend's rules ask. */
  skipped?: number;
  /** Shown instead of the list when `items` is empty. */
  empty?: ReactNode;
  className?: string;
  testId?: string;
}

/** The badges of an item, in this order. */
export function itemBadges(item: BlendItem, options: { proposed?: boolean; markNew?: boolean } = {}): string[] {
  const badges: string[] = [];
  if (item.section === "curated") badges.push("Added");
  if (item.pinned) badges.push("Pinned");
  if (options.proposed) badges.push("Proposed");
  if ((options.markNew ?? true) && (item as BlendTrackItem).new === true) badges.push("New");
  return badges;
}

function ItemNote({ badges, reason, substitute }: { badges: string[]; reason: ReactNode; substitute: string | null }) {
  const hasReason = reason !== null && reason !== undefined && reason !== false && reason !== "";
  return (
    <span className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-0.5" data-testid="blend-item-note">
      {/* the spaces between the parts keep them apart where the row's description is read as one string */}
      {badges.map((b) => (
        <Fragment key={b}>
          <ToneBadge tone="neutral" className="py-0">
            {b}
          </ToneBadge>{" "}
        </Fragment>
      ))}
      {hasReason && <span className="min-w-0 text-pretty">{reason}</span>}
      {hasReason && substitute ? " " : null}
      {substitute && (
        <span className="min-w-0 text-pretty" data-testid="blend-substitute">
          {substitute}
        </span>
      )}
    </span>
  );
}

function ReferenceRow({
  item,
  number,
  note,
  showAlbum,
  spacer,
  feedback,
  trailing,
  rowProps,
}: {
  item: BlendItem;
  number: number;
  note: ReactNode;
  showAlbum: boolean;
  spacer: boolean;
  feedback?: ReactNode;
  trailing?: ReactNode;
  rowProps?: HTMLAttributes<HTMLDivElement>;
}) {
  const id = useId();
  const reference = item.reference;
  const title = reference?.title || item.track?.title || "Unknown track";
  const artist = reference?.artist || item.track?.artists.map((a) => a.name).join(", ") || "Unknown artist";
  const album = reference?.album || item.track?.album?.title || null;
  const reason = unplayableReason(item) ?? "Can’t be played right now";
  const { className: extraClass, ...extra } = rowProps ?? {};
  return (
    <div
      {...extra}
      role="listitem"
      tabIndex={0}
      aria-label={`${title} by ${artist}, you can’t play it: ${reason}`}
      aria-describedby={note ? id : undefined}
      data-testid="blend-reference-row"
      data-reason={reference?.reason ?? item.availability.code}
      className={cn(
        "grid min-w-0 items-center gap-3 rounded-lg px-2 py-1.5 text-muted-foreground outline-none focus-visible:bg-accent/60 focus-visible:ring-2 focus-visible:ring-ring",
        "grid-cols-[auto_2rem_minmax(0,1fr)_auto]",
        showAlbum && "md:grid-cols-[auto_2rem_minmax(0,1.5fr)_minmax(0,1fr)_auto]",
        extraClass,
      )}
    >
      <div className="flex items-center">{spacer && <span className="block size-4" aria-hidden />}</div>
      <div className="grid size-8 place-items-center">
        <span className="font-mono text-xs tabular-nums">{number}</span>
      </div>
      <div className="min-w-0">
        <span className="block truncate text-sm font-medium text-foreground">{title}</span>
        <span className="block truncate text-xs">
          {artist}
          {album && <span className={cn(showAlbum && "md:hidden")}> · {album}</span>}
        </span>
        <span className="block text-xs" data-testid="blend-reference-reason">
          You can’t play it: {reason}
        </span>
        {note && (
          <div id={id} className="mt-0.5 min-w-0 text-xs">
            {note}
          </div>
        )}
        {feedback && <div className="mt-1 min-w-0">{feedback}</div>}
      </div>
      {showAlbum && <span className="hidden min-w-0 truncate text-sm md:block">{album ?? "—"}</span>}
      <div className="flex items-center gap-1">{trailing}</div>
    </div>
  );
}

export function BlendTrackList<T extends BlendItem = BlendItem>({
  items,
  label,
  blendId,
  playScope,
  proposed,
  reason,
  feedback,
  trailing,
  menuExtra,
  rowProps,
  numberFrom = 1,
  markNew = true,
  showAlbum = true,
  showArtwork = false,
  selectable = true,
  limit = 200,
  hidden = 0,
  skipped = 0,
  empty,
  className,
  testId = "blend-track-list",
}: BlendTrackListProps<T>) {
  const canEdit = useCanEditMetadata();
  const scope = playScope ?? items;
  const playable = useMemo(() => scope.filter(isPlayableItem), [scope]);
  const tracks = useMemo(() => playable.map((item) => item.track), [playable]);
  const playIndex = useMemo(() => new Map<BlendItem, number>(playable.map((item, i) => [item, i])), [playable]);
  const ownPlayable = useMemo(() => items.filter(isPlayableItem), [items]);
  const ownTracks = useMemo(() => ownPlayable.map((item) => item.track), [ownPlayable]);
  const ownIndex = useMemo(() => new Map<BlendItem, number>(ownPlayable.map((item, i) => [item, i])), [ownPlayable]);
  const order = useMemo(() => ownTracks.map((t) => t.id), [ownTracks]);
  const selection = useTrackSelection(order);
  const context = useMemo(() => blendContext(blendId), [blendId]);
  const step = Math.max(1, limit);
  const [shown, setShown] = useState(step);
  const enabled = selectable && canEdit && ownTracks.length > 0;

  const footnotes = (hidden > 0 || skipped > 0) && (
    <p className="text-xs text-muted-foreground" data-testid="blend-track-list-left-out">
      {[hiddenText(hidden), skippedText(skipped)].filter(Boolean).join(" ")}
    </p>
  );

  if (items.length === 0) {
    return (
      <div className={cn("grid min-w-0 gap-2", className)} data-testid={testId}>
        {empty}
        {footnotes}
      </div>
    );
  }

  const reasonOf = (item: T): ReactNode => (reason === false ? null : reason ? reason(item) : (item.reason?.text ?? null));
  return (
    <div className={cn("grid min-w-0 gap-2", className)} data-testid={testId}>
      {enabled && <SelectionToolbar selection={selection} tracks={ownTracks} total={ownTracks.length} />}
      <div role="list" aria-label={label} className="grid min-w-0 gap-0.5">
        {items.slice(0, shown).map((item, index) => {
          const number = numberFrom + index;
          const badges = itemBadges(item, { proposed: proposed?.(item), markNew });
          const why = reasonOf(item);
          const substitute = substituteNote(item);
          const note = badges.length > 0 || (why !== null && why !== undefined && why !== "") || substitute ? <ItemNote badges={badges} reason={why} substitute={substitute} /> : null;
          const given = feedback?.(item);
          const below = given ? <div data-testid="blend-item-feedback">{given}</div> : undefined;
          const key = `${item.key}:${index}`;
          if (isPlayableItem(item)) {
            const at = playIndex.get(item);
            const own = ownIndex.get(item) ?? 0;
            return (
              <TrackRow
                key={key}
                track={item.track}
                number={number}
                // an item that isn't in `playScope` plays its own list
                onPlay={() => (at !== undefined ? playTracks(tracks, at, { context }) : playTracks(ownTracks, own, { context }))}
                showAlbum={showAlbum}
                showArtwork={showArtwork}
                selected={enabled && selection.isSelected(item.track.id)}
                leading={enabled ? <SelectCheckbox selection={selection} id={item.track.id} label={item.track.title} /> : undefined}
                menuExtra={menuExtra ? (kit) => menuExtra(item, kit) : undefined}
                trailingMeta={trailing?.(item)}
                note={note ?? undefined}
                below={below}
                rowProps={rowProps?.(item, index)}
              />
            );
          }
          return (
            <ReferenceRow
              key={key}
              item={item}
              number={number}
              note={note}
              showAlbum={showAlbum}
              spacer={enabled}
              feedback={below}
              trailing={trailing?.(item)}
              rowProps={rowProps?.(item, index)}
            />
          );
        })}
      </div>
      {items.length > shown && (
        <Button variant="outline" className="justify-self-start" onClick={() => setShown((n) => n + step)} data-testid="blend-track-list-more">
          Show {Math.min(step, items.length - shown).toLocaleString("en-US")} more of {items.length.toLocaleString("en-US")}
        </Button>
      )}
      {footnotes}
    </div>
  );
}
