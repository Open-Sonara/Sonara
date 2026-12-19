"use client";

/**
 * Sonara Time Machine (Phase 41): a list of resolved items (`items.resolve`), in the API's order with their positions.
 * Playable items are the library's own `TrackRow`s (the same rows, menus, keyboard, selection and touch behaviour as
 * every track list; playing one plays the list's playable tracks from it in the client-only context
 * `{ type: "timemachine", id }`). References stay in their place as rows that can't be played: title, artist, album and
 * why (never a play control, never played by Enter, double-click or a tap). Each row can carry an evidence line ("Played
 * 42 times in 2019", "First known listen: …"), the substitution note ("A version you approved to play instead: …") and
 * a "Suggestion" badge, which every recommendation always gets. Long lists show `limit` rows at a time.
 */
import { useId, useMemo, useState, type ReactNode } from "react";
import { useCanEditMetadata } from "@/components/metadata/use-metadata-actions";
import { TrackRow } from "@/components/library/track-list";
import type { MenuKit } from "@/components/library/menu-kit";
import { PlaySourceScope } from "@/components/library/play-source-scope";
import { SelectCheckbox, SelectionToolbar, useTrackSelection } from "@/components/library/track-selection";
import { Button } from "@/components/ui/button";
import { ToneBadge } from "@/components/ui/tone-badge";
import { playTracks } from "@/lib/library/play";
import { EVIDENCE_KIND_LABELS, evidenceKinds, evidenceSummary, isPlayableItem, isSuggestion, referenceReason, substitutionNote, timeMachineContext, type TimeMachineItem } from "@/lib/timemachine/items";
import { cn } from "@/lib/utils";

export interface ItemListProps {
  items: TimeMachineItem[];
  /** The list's accessible name ("Most played in 2019"). */
  label: string;
  /** Playback context id (`{ type: "timemachine", id }`), unique per list, e.g. `mix:<id>` or `on-this-day:2019`. */
  contextId: string | null;
  /** The evidence line: a function per item, `false` for none; default `evidenceSummary(item, { period })`. */
  evidence?: false | ((item: TimeMachineItem) => ReactNode);
  /** The period the evidence speaks of, for the default line ("Played 42 times in 2019"). */
  period?: string;
  /** Badges for every evidence kind ("Played", "In a playlist"…). "Suggestion" is always shown. */
  showEvidenceKinds?: boolean;
  /** Substitution notes: `changed` (default: only when another recording plays), `all`, or `none`. */
  substitution?: "changed" | "all" | "none";
  /** The row number: the item's API `position` + 1 (default), or its index in `items` + 1. */
  numbering?: "position" | "index";
  showAlbum?: boolean;
  showArtwork?: boolean;
  /** Checkbox selection for metadata editors, as in `TrackList` (default true). */
  selectable?: boolean;
  /** More rows for a playable item's menus. */
  menuExtra?: (item: TimeMachineItem, kit: MenuKit) => ReactNode;
  /** Controls at the end of a reference row (e.g. "Add to wishlist"). */
  referenceActions?: (item: TimeMachineItem) => ReactNode;
  /** Extra content at the end of any row, before its own controls. */
  trailing?: (item: TimeMachineItem) => ReactNode;
  /** Rows shown at first and added by "Show more" (default 200). */
  limit?: number;
  /** Recordings the answer left out because the person's restrictions hide them (`hidden`). */
  hidden?: number;
  /** References the answer left out because the person chose to skip them (`skipped`). */
  skipped?: number;
  /** Shown instead of the list when `items` is empty. */
  empty?: ReactNode;
  className?: string;
  testId?: string;
}

/** The line under a row's names, or null when there's nothing to say. */
function itemNote(item: TimeMachineItem, line: ReactNode, showKinds: boolean, substitution: "changed" | "all" | "none"): ReactNode {
  const suggestion = isSuggestion(item);
  const kinds = showKinds ? evidenceKinds(item).filter((k) => k !== "recommended").map((k) => EVIDENCE_KIND_LABELS[k] ?? k) : [];
  const sub = substitutionNote(item, substitution);
  if (!suggestion && kinds.length === 0 && (line === null || line === undefined || line === false || line === "") && !sub) return null;
  return (
    <span className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-0.5" data-testid="timemachine-item-note">
      {suggestion && (
        <ToneBadge tone="neutral" className="py-0">
          Suggestion
        </ToneBadge>
      )}
      {kinds.map((k) => (
        <ToneBadge key={k} tone="neutral" className="py-0">
          {k}
        </ToneBadge>
      ))}
      {line && <span className="min-w-0">{line}</span>}
      {sub && (
        <span className="min-w-0" data-testid="timemachine-substitution">
          {sub}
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
  actions,
  trailing,
}: {
  item: TimeMachineItem;
  number: number;
  note: ReactNode;
  showAlbum: boolean;
  spacer: boolean;
  actions?: ReactNode;
  trailing?: ReactNode;
}) {
  const id = useId();
  const reference = item.reference;
  const title = reference?.title || item.track?.title || "Unknown recording";
  const artist = reference?.artist || item.track?.artists.map((a) => a.name).join(", ") || "Unknown artist";
  const album = reference?.album || item.track?.album?.title || null;
  const reason = referenceReason(item) ?? "Can’t be played now";
  return (
    <div
      role="listitem"
      tabIndex={0}
      aria-label={`${title} by ${artist}, can’t be played: ${reason}`}
      aria-describedby={note ? id : undefined}
      data-testid="timemachine-reference-row"
      data-reason={reference?.reason}
      className={cn(
        "grid min-w-0 items-center gap-3 rounded-lg px-2 py-1.5 text-muted-foreground outline-none focus-visible:bg-accent/60 focus-visible:ring-2 focus-visible:ring-ring",
        "grid-cols-[auto_2rem_minmax(0,1fr)_auto]",
        showAlbum && "md:grid-cols-[auto_2rem_minmax(0,1.5fr)_minmax(0,1fr)_auto]",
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
        <span className="block text-xs" data-testid="timemachine-reference-reason">
          Can’t be played: {reason}
        </span>
        {note && (
          <div id={id} className="mt-0.5 min-w-0 text-xs">
            {note}
          </div>
        )}
      </div>
      {showAlbum && <span className="hidden min-w-0 truncate text-sm md:block">{album ?? "—"}</span>}
      <div className="flex items-center gap-1">
        {trailing}
        {actions}
      </div>
    </div>
  );
}

export function ItemList({
  items,
  label,
  contextId,
  evidence,
  period,
  showEvidenceKinds = false,
  substitution = "changed",
  numbering = "position",
  showAlbum = true,
  showArtwork = false,
  selectable = true,
  menuExtra,
  referenceActions,
  trailing,
  limit = 200,
  hidden = 0,
  skipped = 0,
  empty,
  className,
  testId = "timemachine-item-list",
}: ItemListProps) {
  const canEdit = useCanEditMetadata();
  const playable = useMemo(() => items.filter(isPlayableItem), [items]);
  const tracks = useMemo(() => playable.map((item) => item.track), [playable]);
  const playIndex = useMemo(() => new Map<TimeMachineItem, number>(playable.map((item, i) => [item, i])), [playable]);
  const order = useMemo(() => tracks.map((t) => t.id), [tracks]);
  const selection = useTrackSelection(order);
  const context = useMemo(() => timeMachineContext(contextId), [contextId]);
  const [shown, setShown] = useState(Math.max(1, limit));
  const enabled = selectable && canEdit && tracks.length > 0;
  const step = Math.max(1, limit);

  const footnotes = (hidden > 0 || skipped > 0) && (
    <p className="text-xs text-muted-foreground" data-testid="timemachine-item-list-left-out">
      {hidden > 0 && <>{hidden === 1 ? "1 recording is" : `${hidden.toLocaleString("en-US")} recordings are`} hidden by your library restrictions. </>}
      {skipped > 0 && <>{skipped === 1 ? "1 recording that can’t be played now is" : `${skipped.toLocaleString("en-US")} recordings that can’t be played now are`} left out, as your Time Machine settings ask.</>}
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

  const line = (item: TimeMachineItem): ReactNode => (evidence === false ? null : evidence ? evidence(item) : evidenceSummary(item, { period }));
  return (
    <PlaySourceScope context={context}>
      <div className={cn("grid min-w-0 gap-2", className)} data-testid={testId}>
        {enabled && <SelectionToolbar selection={selection} tracks={tracks} total={tracks.length} />}
        <div role="list" aria-label={label} className="grid min-w-0 gap-0.5">
          {items.slice(0, shown).map((item, index) => {
            const number = numbering === "index" ? index + 1 : item.position + 1;
            const note = itemNote(item, line(item), showEvidenceKinds, substitution);
            const key = `${item.position}:${item.key}:${index}`;
            if (isPlayableItem(item)) {
              const at = playIndex.get(item) ?? 0;
              return (
                <TrackRow
                  key={key}
                  track={item.track}
                  number={number}
                  onPlay={() => playTracks(tracks, at, { context })}
                  showAlbum={showAlbum}
                  showArtwork={showArtwork}
                  selected={enabled && selection.isSelected(item.track.id)}
                  leading={enabled ? <SelectCheckbox selection={selection} id={item.track.id} label={item.track.title} /> : undefined}
                  menuExtra={menuExtra ? (kit) => menuExtra(item, kit) : undefined}
                  trailingMeta={trailing?.(item)}
                  note={note}
                />
              );
            }
            return <ReferenceRow key={key} item={item} number={number} note={note} showAlbum={showAlbum} spacer={enabled} actions={referenceActions?.(item)} trailing={trailing?.(item)} />;
          })}
        </div>
        {items.length > shown && (
          <Button variant="outline" className="justify-self-start" onClick={() => setShown((n) => n + step)} data-testid="timemachine-item-list-more">
            Show {Math.min(step, items.length - shown).toLocaleString("en-US")} more of {items.length.toLocaleString("en-US")}
          </Button>
        )}
        {footnotes}
      </div>
    </PlaySourceScope>
  );
}
