"use client";

/**
 * Sonara Blend (Phase 42), W2: what a person can do with one track of a Blend's playlist, from its row and its menus:
 * their say (votes), leaving it out, another version, a note, pins, the added tracks' order and removing them, and saving
 * it to their own collections. `TrackTools` holds the one dialog that is open, the moves and removals (so they finish
 * when a menu closes), and a live region that says what moved where. `TrackMenuItems` is the menu part of a row
 * (`menuExtra`), and `ReferenceMenu` the same as a button for rows that can't be played (they have no menu of their own).
 */
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { ArrowDown, ArrowDownToLine, ArrowUp, ArrowUpToLine, Ban, FolderPlus, ListX, MessageSquare, MoreHorizontal, Pin, PinOff, Replace, Vote } from "lucide-react";
import { createContext, useCallback, useContext, useMemo, useState, type ReactNode } from "react";
import { toast } from "sonner";
import { SaveToCollectionDialog } from "@/components/blend/collections/save-dialog";
import { itemTitle, SayDialog, canSay, type SayChoice } from "@/components/blend/votes/ballot";
import { dropdownKit, type MenuKit } from "@/components/library/menu-kit";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { DropdownMenu, DropdownMenuContent, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { useAuth } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { blendKeys } from "@/lib/blend/keys";
import { isVersionConflict, moveKey, playlistApi, playlistKeys, type Curated } from "@/lib/blend/playlist";
import type { BlendDetail, BlendItem } from "@/lib/blend/types";
import type { Ballot, Note, VoteRule } from "@/lib/blend/votes";
import { LeaveOutDialog, NoteDialog, problemText, VersionsDialog } from "./track-dialogs";
import { isClosed } from "../music/page-parts";

/** Where a row is: the added tracks (ordered by hand), the generated ones, or a list outside the playlist. */
export type RowPlace = "added" | "made" | "other";

type Target =
  | { kind: "say"; item: BlendItem; preset?: Partial<SayChoice> }
  | { kind: "leave-out"; item: BlendItem }
  | { kind: "note"; item: BlendItem }
  | { kind: "versions"; item: BlendItem }
  | { kind: "collection"; item: BlendItem }
  | { kind: "remove"; item: BlendItem };

export interface TrackToolsValue {
  blend: BlendDetail;
  rule: VoteRule | null;
  ballots: Map<string, Ballot>;
  notes: Map<string, Note[]>;
  curated: Curated | undefined;
  /** The added tracks' keys, in their order. */
  order: string[];
  /** A change of order is on its way (more moves wait). */
  moving: boolean;
  open: (target: Target) => void;
  pin: (item: BlendItem, hideName?: boolean) => void;
  unpin: (item: BlendItem) => void;
  /** Move an added track to `index` (0-based) among the added ones. */
  move: (key: string, index: number) => void;
}

const ToolsContext = createContext<TrackToolsValue | null>(null);

export function useTrackTools(): TrackToolsValue {
  const tools = useContext(ToolsContext);
  if (!tools) throw new Error("useTrackTools() needs <TrackTools> around it");
  return tools;
}

/** The row of a recording key in the page (rows carry `data-blend-key`). */
function rowOf(key: string): HTMLElement | null {
  return document.querySelector<HTMLElement>(`[data-blend-key="${CSS.escape(key)}"]`);
}

/** Focus what `find` gives once the list has rendered again and a closing dialog has given focus back. */
function focusSoon(find: () => HTMLElement | null | undefined) {
  setTimeout(() => requestAnimationFrame(() => find()?.focus()), 0);
}

export interface TrackToolsProps {
  blend: BlendDetail;
  rule: VoteRule | null;
  ballots: Map<string, Ballot>;
  notes: Map<string, Note[]>;
  curated: Curated | undefined;
  /** Where focus goes when the last added track is removed (the section's heading). */
  fallbackFocus?: () => HTMLElement | null;
  children: ReactNode;
}

export function TrackTools({ blend, rule, ballots, notes, curated, fallbackFocus, children }: TrackToolsProps) {
  const queryClient = useQueryClient();
  const [target, setTarget] = useState<Target | null>(null);
  const [open, setOpen] = useState(false);
  const [said, setSaid] = useState("");
  const order = useMemo(() => (curated?.added ?? []).map((c) => c.key), [curated]);

  const announce = (text: string) => setSaid((now) => (now === text ? `${text}\u00a0` : text));
  const stored = (answer: Curated) => {
    queryClient.setQueryData(playlistKeys.curated(blend.id), answer);
    void queryClient.invalidateQueries({ queryKey: blendKeys.tracks(blend.id), refetchType: "active" });
  };
  const failed = (error: unknown, fallback: string) => {
    if (isVersionConflict(error)) {
      void queryClient.invalidateQueries({ queryKey: blendKeys.tracks(blend.id) });
      toast.error("Someone changed the added tracks meanwhile. They’re loaded again: try once more.");
      announce("Someone changed the added tracks meanwhile. They’re loaded again.");
      return;
    }
    toast.error(problemText(error, fallback));
  };

  const reorder = useMutation({
    mutationFn: ({ next, version }: { key: string; next: string[]; title: string; version: number }) => playlistApi.reorder(blend.id, version, next),
    onSuccess: (answer, { key, next, title }) => {
      stored(answer);
      announce(`${title} moved to place ${next.indexOf(key) + 1} of ${next.length}.`);
      focusSoon(() => rowOf(key));
    },
    onError: (error) => failed(error, "Couldn’t move it."),
  });
  const pinning = useMutation({
    mutationFn: ({ item, pin, hideName }: { item: BlendItem; pin: boolean; hideName: boolean }) => (pin ? playlistApi.pin(blend.id, item.key, hideName) : playlistApi.unpin(blend.id, item.key)),
    onSuccess: (answer, { item, pin }) => {
      stored(answer);
      toast.success(pin ? `Pinned: “${itemTitle(item)}” stays when the playlist changes.` : `Unpinned “${itemTitle(item)}”.`);
    },
    onError: (error) => failed(error, "Couldn’t change the pin."),
  });
  const removing = useMutation({
    mutationFn: (item: BlendItem) => playlistApi.remove(blend.id, item.key),
    onSuccess: (answer, item) => {
      const at = order.indexOf(item.key);
      const left = order.filter((k) => k !== item.key);
      stored(answer);
      announce(`Removed ${itemTitle(item)}.`);
      // focus goes to the row that took its place, else the one before, else the section
      const next = left[Math.min(at, left.length - 1)];
      focusSoon(() => (next ? rowOf(next) : null) ?? fallbackFocus?.());
    },
    onError: (error) => failed(error, "Couldn’t remove it."),
  });

  const move = useCallback(
    (key: string, index: number) => {
      if (reorder.isPending || !curated) return;
      const next = moveKey(order, key, index);
      if (!next) return;
      const item = curated.added.find((c) => c.key === key);
      reorder.mutate({ key, next, title: item ? itemTitle(item) : "The track", version: curated.version });
    },
    [order, curated, reorder],
  );

  const value: TrackToolsValue = {
    blend,
    rule,
    ballots,
    notes,
    curated,
    order,
    moving: reorder.isPending,
    open: (t) => {
      setTarget(t);
      setOpen(true);
    },
    pin: (item, hideName = false) => pinning.mutate({ item, pin: true, hideName }),
    unpin: (item) => pinning.mutate({ item, pin: false, hideName: false }),
    move,
  };
  const close = (next: boolean) => setOpen(next);
  const ownNote = target ? ((notes.get(target.item.key) ?? []).find((n) => n.yours)?.text ?? null) : null;
  return (
    <ToolsContext.Provider value={value}>
      {children}
      <p role="status" aria-live="polite" className="sr-only" data-testid="blend-playlist-live">
        {said}
      </p>
      {target?.kind === "say" && <SayDialog open={open} onOpenChange={close} item={target.item} ballot={ballots.get(target.item.key)} rule={rule} preset={target.preset} blendId={blend.id} />}
      {target?.kind === "leave-out" && <LeaveOutDialog open={open} onOpenChange={close} blend={blend} item={target.item} />}
      {target?.kind === "note" && <NoteDialog open={open} onOpenChange={close} blendId={blend.id} item={target.item} current={ownNote} />}
      {target?.kind === "versions" && <VersionsDialog open={open} onOpenChange={close} blendId={blend.id} item={target.item} />}
      {target?.kind === "collection" && (
        <SaveToCollectionDialog open={open} onOpenChange={close} blendId={blend.id} keys={[target.item.key]} what={`“${itemTitle(target.item)}”`} defaultName={blend.name} />
      )}
      {target?.kind === "remove" && (
        <ConfirmDialog
          open={open}
          onOpenChange={close}
          title="Remove it from the added tracks?"
          description={`“${itemTitle(target.item)}” leaves the playlist now, for everyone. It can come back when the Blend picks it for everyone, or when someone adds it again.`}
          confirmLabel="Remove"
          destructive
          onConfirm={() => removing.mutateAsync(target.item)}
        />
      )}
    </ToolsContext.Provider>
  );
}

/** What the person may do with a track here, by the Blend's answer (never by role). */
export function trackAbilities(tools: Pick<TrackToolsValue, "blend" | "rule" | "ballots" | "curated">, item: BlendItem, canCollect: boolean) {
  const { blend } = tools;
  const closed = isClosed(blend);
  const say = canSay(tools.rule, tools.ballots.get(item.key));
  const curate = !closed && blend.access.curate && (tools.curated?.can_curate ?? true);
  return {
    say: !closed && blend.access.vote && (say.react || say.veto || say.approve),
    leaveOut: !closed && blend.access.vote,
    suggest: !closed && blend.access.suggest,
    curate,
    collect: canCollect,
  };
}

/** The Blend's part of a track's menu (in the row's own menu and context menu). */
export function TrackMenuItems({ item, kit, place, empty = null, separator = true }: { item: BlendItem; kit: MenuKit; place: RowPlace; empty?: ReactNode; separator?: boolean }) {
  const tools = useTrackTools();
  const { user } = useAuth();
  const may = trackAbilities(tools, item, hasPermission(user, "collections.use"));
  const own = (tools.notes.get(item.key) ?? []).some((n) => n.yours);
  const at = tools.order.indexOf(item.key);
  const added = place === "added" && at >= 0;
  const items: ReactNode[] = [];
  if (may.say)
    items.push(
      <kit.Item key="say" onSelect={() => tools.open({ kind: "say", item })}>
        <Vote aria-hidden /> Your say…
      </kit.Item>,
    );
  if (may.leaveOut)
    items.push(
      <kit.Item key="out" onSelect={() => tools.open({ kind: "leave-out", item })}>
        <Ban aria-hidden /> Leave out…
      </kit.Item>,
    );
  if (may.suggest && place !== "other")
    items.push(
      <kit.Item key="versions" onSelect={() => tools.open({ kind: "versions", item })}>
        <Replace aria-hidden /> Suggest another version…
      </kit.Item>,
    );
  if (may.suggest)
    items.push(
      <kit.Item key="note" onSelect={() => tools.open({ kind: "note", item })}>
        <MessageSquare aria-hidden /> {own ? "Edit your note…" : "Write a note…"}
      </kit.Item>,
    );
  if (may.curate && place === "made" && !item.pinned) {
    items.push(
      <kit.Item key="pin" onSelect={() => tools.pin(item)}>
        <Pin aria-hidden /> Pin
      </kit.Item>,
      <kit.Item key="pin-hidden" onSelect={() => tools.pin(item, true)}>
        <Pin aria-hidden /> Pin without my name
      </kit.Item>,
    );
  }
  if (may.curate && item.pinned)
    items.push(
      <kit.Item key="unpin" onSelect={() => tools.unpin(item)}>
        <PinOff aria-hidden /> Unpin
      </kit.Item>,
    );
  if (may.curate && added) {
    const last = tools.order.length - 1;
    items.push(
      <kit.Item key="up" disabled={at === 0 || tools.moving} onSelect={() => tools.move(item.key, at - 1)}>
        <ArrowUp aria-hidden /> Move up
      </kit.Item>,
      <kit.Item key="down" disabled={at === last || tools.moving} onSelect={() => tools.move(item.key, at + 1)}>
        <ArrowDown aria-hidden /> Move down
      </kit.Item>,
      <kit.Item key="top" disabled={at === 0 || tools.moving} onSelect={() => tools.move(item.key, 0)}>
        <ArrowUpToLine aria-hidden /> Move to the top
      </kit.Item>,
      <kit.Item key="bottom" disabled={at === last || tools.moving} onSelect={() => tools.move(item.key, last)}>
        <ArrowDownToLine aria-hidden /> Move to the bottom
      </kit.Item>,
      <kit.Item key="remove" variant="destructive" onSelect={() => tools.open({ kind: "remove", item })}>
        <ListX aria-hidden /> Remove from the playlist
      </kit.Item>,
    );
  }
  if (may.collect)
    items.push(
      <kit.Item key="collect" onSelect={() => tools.open({ kind: "collection", item })}>
        <FolderPlus aria-hidden /> Save to my collections…
      </kit.Item>,
    );
  if (items.length === 0) return empty;
  return (
    <>
      {separator && <kit.Separator />}
      {items}
    </>
  );
}

/** A "More" button with the Blend's menu, for rows that can't be played (they have no menu of their own). */
export function ReferenceMenu({ item, place }: { item: BlendItem; place: RowPlace }) {
  const title = item.reference?.title || item.track?.title || "this track";
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button variant="ghost" size="icon-sm" aria-label={`More actions for ${title}`}>
          <MoreHorizontal aria-hidden />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="min-w-56">
        <TrackMenuItems item={item} kit={dropdownKit} place={place} separator={false} empty={<p className="px-2 py-1.5 text-sm text-muted-foreground">Nothing you can do with it here.</p>} />
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
