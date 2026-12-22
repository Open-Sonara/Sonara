"use client";

/**
 * Sonara Blend (Phase 42), W2: `/blends/[id]/playlist`. The playlist as it stands: what people added (in their order,
 * with who and their note) and what was made for everyone, each track with its reason, pins, notes and votes; play and
 * shuffle in the Blend's context; what you can't play and why; what changed; a new playlist with its job and cooldown;
 * keeping it in your playlists, saving or sharing it as an ordinary playlist; and "Why these tracks?". People with
 * `curate` add, remove and reorder the added tracks (drag, Alt with the arrow keys, or the row's menu).
 */
import { useQuery } from "@tanstack/react-query";
import { GripVertical, ListMusic, Plus, Share2, Sparkles } from "lucide-react";
import { useMemo, useRef, useState, type DragEvent, type HTMLAttributes, type KeyboardEvent, type ReactNode, type RefObject } from "react";
import { useBlend } from "@/components/blend/blend-shell";
import { BlendItemActions, type SavedPlaylist } from "@/components/blend/shared/item-actions";
import { BlendTrackList } from "@/components/blend/shared/blend-track-list";
import { personLabel } from "@/components/blend/shared/person";
import { BlendWarnings } from "@/components/blend/shared/warnings";
import { BallotLine } from "@/components/blend/votes/ballot";
import { Button } from "@/components/ui/button";
import { useVisualizerFor } from "@/components/visualizer/neighbors/visualizer-for";
import { EmptyState, ListSkeleton } from "@/components/ui/states";
import { blendsApi, retryBlends } from "@/lib/blend/api";
import { isPlayableItem, type BlendPlaylist, type BlendTrackItem } from "@/lib/blend/items";
import { blendKeys } from "@/lib/blend/keys";
import { addedRows, playlistApi, playlistKeys, sizeText, type Curated, type CuratedItem } from "@/lib/blend/playlist";
import type { BlendDetail, BlendItem } from "@/lib/blend/types";
import { ballotMap, notesMap, votesApi, voteKeys } from "@/lib/blend/votes";
import { useCanCreatePlaylists } from "@/lib/library/use-playlists";
import { formatDate } from "@/lib/utils/format";
import { cn } from "@/lib/utils";
import { ClosedNote, isClosed, PageSection, QueryProblem, tracksText } from "../music/page-parts";
import { AddTracksDialog } from "./add-dialog";
import { PlaylistChanges } from "./changes";
import { KeepSwitch, SharePlaylistDialog } from "./keep-share";
import { PlaylistRefresh } from "./refresh";
import { ReferenceMenu, TrackMenuItems, TrackTools, useTrackTools, type RowPlace } from "./tools";
import { WhyTheseTracks } from "./why";

type Row = BlendTrackItem & Partial<CuratedItem>;

/** The words under an added track: who added it, their note, and why it's out of the playlist at the moment. */
export function addedReason(item: Row): string {
  const who = item.reason?.text || (item.by ? `Added by ${personLabel(item.by)}` : "Added by someone in this Blend");
  const parts = [who];
  if (item.note) parts.push(`“${item.note}”`);
  if (item.in_playlist === false) parts.push("Not in the playlist at the moment: a veto, something left out or a rule keeps it out.");
  return parts.join(" · ");
}

/** The words under a generated track: its reason, and who pinned it. */
export function madeReason(item: BlendItem, pinnedBy: Map<string, CuratedItem>): string | null {
  const pin = item.pinned ? pinnedBy.get(item.key) : undefined;
  const pinned = pin ? `Pinned by ${pin.by ? personLabel(pin.by) : "someone in this Blend"}${pin.note ? `: “${pin.note}”` : ""}` : null;
  return [item.reason?.text ?? null, pinned].filter(Boolean).join(" · ") || null;
}

export function BlendPlaylistPage() {
  const blend = useBlend();
  const tracks = useQuery({ queryKey: blendKeys.tracks(blend.id), queryFn: () => blendsApi.tracks(blend.id), retry: retryBlends });
  if (tracks.isPending) return <ListSkeleton rows={8} />;
  if (tracks.isError) return <QueryProblem error={tracks.error} title="Couldn’t load the playlist" onRetry={() => void tracks.refetch()} />;
  return <Playlist blend={blend} playlist={tracks.data} />;
}

function Playlist({ blend, playlist }: { blend: BlendDetail; playlist: BlendPlaylist }) {
  const closed = isClosed(blend);
  const viz = useVisualizerFor("blend", blend.id, blend.name);
  const curated = useQuery({ queryKey: playlistKeys.curated(blend.id), queryFn: () => playlistApi.curated(blend.id), retry: retryBlends });
  const votes = useQuery({ queryKey: voteKeys.playlist(blend.id), queryFn: () => votesApi.votes(blend.id), retry: retryBlends });
  const notes = useQuery({ queryKey: voteKeys.notes(blend.id), queryFn: () => votesApi.notes(blend.id), retry: retryBlends });
  // added tracks a veto or a rule keeps out aren't in the playlist's ballots and notes
  const outside = useMemo(() => (curated.data?.added ?? []).filter((c) => !c.in_playlist).map((c) => c.key), [curated.data]);
  const extraVotes = useQuery({ queryKey: voteKeys.some(blend.id, outside), queryFn: () => votesApi.votes(blend.id, outside), enabled: outside.length > 0, retry: retryBlends });
  const extraNotes = useQuery({ queryKey: [...voteKeys.notes(blend.id), ...outside], queryFn: () => votesApi.notes(blend.id, outside), enabled: outside.length > 0, retry: retryBlends });
  const ballots = useMemo(() => new Map([...ballotMap(votes.data), ...ballotMap(extraVotes.data)]), [votes.data, extraVotes.data]);
  const noteMap = useMemo(() => new Map([...notesMap(notes.data), ...notesMap(extraNotes.data)]), [notes.data, extraNotes.data]);
  const rule = votes.data?.rule ?? null;
  const headingRef = useRef<HTMLSpanElement>(null);
  const [adding, setAdding] = useState(false);
  const [sharing, setSharing] = useState(false);
  const canCreate = useCanCreatePlaylists();

  const head = playlist.snapshot;
  const added = useMemo(() => addedRows(curated.data, playlist.items), [curated.data, playlist.items]);
  const byKey = useMemo(() => new Map(added.map((r) => [r.key, r])), [added]);
  // one list of the same objects for playing from any row: the added rows stand in for their playlist items
  const scope = useMemo(() => playlist.items.map((i) => (i.section === "curated" ? (byKey.get(i.key) ?? i) : i)), [playlist.items, byKey]);
  const made = useMemo(() => scope.filter((i) => i.section !== "curated"), [scope]);
  const pinnedBy = useMemo(() => new Map((curated.data?.pinned ?? []).map((p) => [p.key, p])), [curated.data]);
  const inPlaylist = useMemo(() => new Set(playlist.items.map((i) => i.key)), [playlist.items]);
  const curate = !closed && blend.access.curate;
  const suggest = !closed && blend.access.suggest;

  const saveSnapshot = head
    ? async (name: string): Promise<SavedPlaylist> => {
        const saved = await playlistApi.saveSnapshotPlaylist(blend.id, head.id, name);
        return { playlist_id: saved.playlist_id, name: saved.name, added: saved.added, left_out: saved.skipped.length };
      }
    : undefined;

  if (!head) {
    return (
      <div className="grid min-w-0 gap-6">
        <ClosedNote blend={blend} />
        <EmptyState
          icon={ListMusic}
          title="No playlist yet"
          description={
            blend.job
              ? "The first playlist is being made."
              : blend.access.generate && !closed
                ? "Make the first one now, or wait for the Blend’s schedule."
                : "It comes with the Blend’s schedule, or when someone who may make playlists asks for one."
          }
          className="max-w-3xl"
        />
        {viz.offered && (
          <Button variant="outline" className="w-fit gap-2" onClick={viz.open} data-testid="viz-for">
            <Sparkles className="size-4" aria-hidden /> {viz.label}…
          </Button>
        )}
        {viz.dialog}
        <PlaylistRefresh blend={blend} />
      </div>
    );
  }

  const feedback = (item: BlendItem) => <RowBallot item={item} />;

  return (
    <div className="grid min-w-0 gap-6">
      <ClosedNote blend={blend} />
      <section className="grid min-w-0 gap-4" aria-labelledby="blend-playlist-heading">
        <div className="grid gap-1">
          <h2 id="blend-playlist-heading" className="text-lg font-semibold tracking-[-0.01em]">
            Playlist
          </h2>
          <p className="text-sm text-muted-foreground" data-testid="blend-playlist-size">
            {[head.number ? `Playlist ${head.number}` : null, `made ${formatDate(head.created_at)}`, head.trigger_label, sizeText(head)].filter(Boolean).join(" · ")}
          </p>
          <PlaylistChanges blendId={blend.id} head={head} />
        </div>
        <BlendItemActions
          items={scope}
          blendId={blend.id}
          label={blend.name}
          playlistName={blend.name}
          onSave={saveSnapshot}
          saveNote={`The tracks of this playlist you can see, in this order; music outside the library gets an empty place that fills when it arrives. It doesn’t change with the Blend.`}
          extraMenu={viz.offered ? viz.menuItem : undefined}
          extraButtons={
            <>
              {(curate || suggest) && (
                <Button variant="outline" size="lg" className="h-11 gap-2 rounded-full px-4" onClick={() => setAdding(true)} data-testid="blend-add-tracks">
                  <Plus className="size-4" aria-hidden /> {curate ? "Add tracks" : "Suggest tracks"}
                </Button>
              )}
              {canCreate && playlist.items.some(isPlayableItem) && (
                <Button variant="outline" size="lg" className="h-11 gap-2 rounded-full px-4" onClick={() => setSharing(true)} data-testid="blend-share-playlist">
                  <Share2 className="size-4" aria-hidden /> Share as a playlist
                </Button>
              )}
            </>
          }
        />
        <PlaylistRefresh blend={blend} />
        <KeepSwitch blend={blend} />
        <BlendWarnings warnings={[...head.warnings, ...playlist.warnings]} omit={["restricted_hidden"]} label="About this playlist" />
      </section>
      <TrackTools blend={blend} rule={rule} ballots={ballots} notes={noteMap} curated={curated.data} fallbackFocus={() => headingRef.current}>
        {(added.length > 0 || curate) && (
          <AddedSection blend={blend} rows={added} scope={scope} feedback={feedback} headingRef={headingRef} curated={curated.data} curatedError={curated.isError ? curated.error : null} onRetry={() => void curated.refetch()} />
        )}
        <PageSection
          title="Made for everyone"
          headingId="blend-made-heading"
          description={made.length > 0 ? `${tracksText(made.length)}, from what the people in this Blend share.` : undefined}
          testId="blend-made-section"
        >
          <BlendTrackList
            items={made}
            label="Made for everyone"
            blendId={blend.id}
            playScope={scope}
            numberFrom={added.length + 1}
            reason={(item) => madeReason(item, pinnedBy)}
            proposed={(item) => ballots.get(item.key)?.state === "open"}
            feedback={feedback}
            menuExtra={(item, kit) => <TrackMenuItems item={item} kit={kit} place="made" />}
            trailing={(item) => (isPlayableItem(item) ? null : <ReferenceMenu item={item} place="made" />)}
            rowProps={(item) => ({ ...({ "data-blend-key": item.key } as object) })}
            hidden={playlist.hidden}
            skipped={playlist.skipped}
            empty={<p className="text-sm text-muted-foreground">Nothing here: every track of this playlist was added by people.</p>}
            testId="blend-made-tracks"
          />
        </PageSection>
      </TrackTools>
      <WhyTheseTracks blendId={blend.id} head={head} shares={playlist.shares} />
      {adding && <AddTracksDialog open={adding} onOpenChange={setAdding} blendId={blend.id} curate={curate} inPlaylist={inPlaylist} />}
      {sharing && <SharePlaylistDialog open={sharing} onOpenChange={setSharing} blend={blend} />}
    </div>
  );
}

function AddedSection({
  blend,
  rows,
  scope,
  feedback,
  headingRef,
  curated,
  curatedError,
  onRetry,
}: {
  blend: BlendDetail;
  rows: Row[];
  scope: readonly BlendItem[];
  feedback: (item: BlendItem) => ReactNode;
  headingRef: RefObject<HTMLSpanElement | null>;
  curated: Curated | undefined;
  curatedError: unknown;
  onRetry: () => void;
}) {
  const tools = useTrackTools();
  const [dragKey, setDragKey] = useState<string | null>(null);
  const [dropIndex, setDropIndex] = useState<number | null>(null);
  const canReorder = !isClosed(blend) && blend.access.curate && Boolean(curated?.can_curate) && tools.order.length > 1;
  const place: RowPlace = "added";

  const endDrag = () => {
    setDragKey(null);
    setDropIndex(null);
  };
  const rowProps = (item: Row): HTMLAttributes<HTMLDivElement> => {
    const at = tools.order.indexOf(item.key);
    const base = { ...({ "data-blend-key": item.key } as object) } as HTMLAttributes<HTMLDivElement>;
    if (!canReorder || at < 0) return base;
    return {
      ...base,
      draggable: true,
      className: cn(dragKey === item.key && "opacity-40", dropIndex === at && dragKey && "shadow-[inset_0_2px_0_0_var(--color-brand)]", dropIndex === at + 1 && dragKey && at === tools.order.length - 1 && "shadow-[inset_0_-2px_0_0_var(--color-brand)]"),
      onDragStart: (event: DragEvent<HTMLDivElement>) => {
        setDragKey(item.key);
        event.dataTransfer.effectAllowed = "move";
        event.dataTransfer.setData("text/plain", item.key);
      },
      onDragEnd: endDrag,
      onDragOver: (event: DragEvent<HTMLDivElement>) => {
        if (!dragKey) return;
        event.preventDefault();
        event.dataTransfer.dropEffect = "move";
        const rect = event.currentTarget.getBoundingClientRect();
        const next = event.clientY < rect.top + rect.height / 2 ? at : at + 1;
        if (next !== dropIndex) setDropIndex(next);
      },
      onDrop: (event: DragEvent<HTMLDivElement>) => {
        event.preventDefault();
        if (dragKey && dropIndex !== null) {
          const from = tools.order.indexOf(dragKey);
          tools.move(dragKey, dropIndex > from ? dropIndex - 1 : dropIndex);
        }
        endDrag();
      },
      onKeyDown: (event: KeyboardEvent<HTMLDivElement>) => {
        if (!event.altKey || event.target !== event.currentTarget) return;
        const last = tools.order.length - 1;
        const to = event.key === "ArrowUp" ? at - 1 : event.key === "ArrowDown" ? at + 1 : null;
        if (to === null) return;
        event.preventDefault();
        if (to >= 0 && to <= last) tools.move(item.key, to);
      },
    };
  };

  return (
    <PageSection
      title={
        <span ref={headingRef} tabIndex={-1} className="outline-none">
          Added by people
        </span>
      }
      headingId="blend-added-heading"
      description={
        <>
          {rows.length > 0 ? `${tracksText(rows.length)} people chose; they stay until someone removes them.` : "Nobody added a track yet."}
          {canReorder && <span id="blend-reorder-help"> Drag a track, or press Alt with the up or down arrow on it, to move it.</span>}
        </>
      }
      testId="blend-added-section"
    >
      <div className="grid gap-2">
        {Boolean(curatedError) && <QueryProblem error={curatedError} title="Couldn’t load who added what" onRetry={onRetry} />}
        <BlendTrackList
            items={rows}
            label="Added by people"
            blendId={blend.id}
            playScope={scope}
            reason={(item) => addedReason(item)}
            proposed={(item) => tools.ballots.get(item.key)?.state === "open"}
            feedback={feedback}
            menuExtra={(item, kit) => <TrackMenuItems item={item} kit={kit} place={place} />}
            trailing={(item) => (
              <>
                {canReorder && <GripVertical className="hidden size-4 cursor-grab text-muted-foreground md:block" aria-hidden />}
                {!isPlayableItem(item) && <ReferenceMenu item={item} place={place} />}
              </>
            )}
            rowProps={rowProps}
            hidden={curated?.hidden ?? 0}
            empty={<p className="text-sm text-muted-foreground">Add tracks from the library with “Add tracks” above.</p>}
            testId="blend-added-tracks"
          />
      </div>
    </PageSection>
  );
}

/** The votes and notes under a row, with the full "your say" dialog. */
function RowBallot({ item }: { item: BlendItem }) {
  const tools = useTrackTools();
  const open = !isClosed(tools.blend) && tools.blend.access.vote;
  return (
    <BallotLine
      item={item}
      ballot={tools.ballots.get(item.key)}
      rule={tools.rule}
      notes={tools.notes.get(item.key) ?? []}
      quick={open}
      onSay={open ? (preset) => tools.open({ kind: "say", item, preset }) : undefined}
      blendId={tools.blend.id}
    />
  );
}
