"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ArrowDown,
  ArrowUp,
  Blend,
  ChevronRight,
  Columns2,
  FolderInput,
  FolderPlus,
  Heart,
  History,
  Import,
  Library,
  ListMusic,
  MoreHorizontal,
  PanelLeftClose,
  PanelLeftOpen,
  Pin,
  Plus,
  Rss,
  Search,
  SeparatorHorizontal,
  Sparkles,
  Puzzle,
  BookmarkPlus,
  Bookmark,
  UserCheck,
  Volume2,
} from "lucide-react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { useEffect, useMemo, useRef, useState, type ComponentType, type DragEvent, type KeyboardEvent } from "react";
import { toast } from "sonner";
import { AlbumEditorDialog, ArtistEditorDialog } from "@/components/metadata/entity-editors";
import { Artwork } from "@/components/player/artwork";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { ContextMenu, ContextMenuContent, ContextMenuItem, ContextMenuSeparator, ContextMenuTrigger } from "@/components/ui/context-menu";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Input } from "@/components/ui/input";
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { PresetPicture } from "@/components/visualizer/preset-picture";
import { playlistsApi, workspaceApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { LibraryEntry, LibraryFilter, LibraryMove, LibrarySort } from "@/lib/api/types";
import { blendKeys } from "@/lib/blend/keys";
import { useCanCreatePlaylists, usePlaylistsIndex } from "@/lib/library/use-playlists";
import { cn } from "@/lib/utils";
import { formatRelativeTime } from "@/lib/utils/format";
import { useMediaQuery } from "@/lib/utils/use-media-query";
import { useWheelScrollX } from "@/lib/utils/use-wheel-scroll-x";
import { playEntry } from "@/lib/workspace/play";
import { LIBRARY_KEY, useLayout, useLibraryEntries, usePanels, useSavePanel } from "@/lib/workspace/use-workspace";
import {
  applyMove,
  buildTree,
  contextKey,
  canNest,
  dropMove,
  entryDetails,
  entryHref,
  entrySubtitle,
  filterDownloads,
  FILTERS,
  folderChoices,
  folderPanelId,
  moveTarget,
  pinMove,
  SORTS,
  visibleRows,
  type DropWhere,
} from "@/lib/workspace/workspace";
import { useDialogStore } from "@/stores/dialog-store";
import { usePlayerStore } from "@/stores/player-store";
import { useLikesStore } from "@/stores/likes-store";
import { useOfflineStore } from "@/stores/offline-store";
import { AddShortcutDialog } from "./add-shortcut-dialog";
import { SidebarResizeHandle, useSidebarResize } from "./sidebar-resize";
import { ThemeAreaBackground } from "@/components/layout/theme-bridge";

const DRAG_ENTRY = "application/x-sonara-library";
export const DRAG_TRACKS = "application/x-sonara-tracks";
export const DRAG_ALBUM = "application/x-sonara-album";
export const RECENT_KEY = [...LIBRARY_KEY, "recent"] as const;

const KIND_ICON = { liked: Heart, blend: Blend, folder: FolderInput, page: Bookmark, genre: Sparkles, module: Puzzle, wishlist: BookmarkPlus } as const;

const REMOVE_TEXT: Record<string, string> = {
  liked: "Liked Songs is hidden from Your Library. Your liked songs stay liked; add it back with + → Add library shortcut.",
  wishlist: "The wishlist is hidden from Your Library. Its items stay; add it back with + → Add library shortcut.",
  playlist: "This playlist is removed from Your Library (hidden if it’s shared with you). The playlist itself isn’t deleted.",
  smart_playlist: "This playlist is removed from Your Library. It isn’t deleted.",
  blend: "The Blend is hidden from Your Library. You stay in it; its page has “Show in Your Library”.",
  album: "The album is unsaved. Its music stays in the library.",
  artist: "The artist is unsaved. Their music stays in the library.",
  genre: "The genre shortcut is removed.",
  page: "The shortcut is removed. The page stays where it was.",
  visualizer: "The preset is removed from Your Library. It isn’t deleted.",
};

function removeText(entry: LibraryEntry): string {
  if (entry.kind === "artist" && entry.followed) return "You stop following this artist (no more new-release alerts in Discover) and it’s unsaved. Their music stays in the library.";
  return REMOVE_TEXT[entry.kind] ?? "It’s removed from Your Library. Nothing is deleted.";
}

export function useInvalidateLibrary() {
  const queryClient = useQueryClient();
  return () => {
    void queryClient.invalidateQueries({ queryKey: LIBRARY_KEY });
    void queryClient.invalidateQueries({ queryKey: queryKeys.playlists });
  };
}

function EntryArt({ entry, size }: { entry: LibraryEntry; size: "sm" | "md" | "lg" }) {
  const box = size === "lg" ? "aspect-square w-full" : size === "md" ? "size-12" : "size-9";
  const Icon = (KIND_ICON as Record<string, typeof Heart>)[entry.kind];
  if (entry.kind === "visualizer") return <PresetPicture url={entry.artwork_url} sizes={size === "lg" ? "160px" : "48px"} className={cn("rounded-md", box)} />;
  if (Icon && !entry.artwork_url && entry.cover_urls.length === 0) {
    return (
      <span aria-hidden className={cn("grid shrink-0 place-items-center rounded-md", box, entry.kind === "liked" ? "bg-gradient-to-br from-brand to-brand/50 text-brand-foreground" : "bg-muted text-muted-foreground")}>
        <Icon className="size-1/2" fill={entry.kind === "liked" ? "currentColor" : "none"} />
      </span>
    );
  }
  if (!entry.artwork_url && entry.cover_urls.length >= 4) {
    return (
      <span aria-hidden className={cn("grid shrink-0 grid-cols-2 overflow-hidden rounded-md", box)}>
        {entry.cover_urls.slice(0, 4).map((u) => (
          <Artwork key={u} src={u} size={64} className="aspect-square w-full" rounded="rounded-none" sizes="24px" />
        ))}
      </span>
    );
  }
  return <Artwork src={entry.artwork_url ?? entry.cover_urls[0] ?? null} size={size === "lg" ? 256 : 64} className={box} rounded={entry.kind === "artist" ? "rounded-full" : "rounded-md"} sizes={size === "lg" ? "160px" : "48px"} />;
}

interface MenuProps {
  entry: LibraryEntry;
  items: LibraryEntry[];
  canReorder: boolean;
  onMove: (body: LibraryMove) => void;
  onRemove: (entry: LibraryEntry) => void;
  onMoveToFolder: (entry: LibraryEntry) => void;
}

/** The actions an entry allows (from the server's `actions`), as menu rows. */
function useEntryActions({ entry, items, canReorder, onMove, onRemove, onMoveToFolder, onEdit }: MenuProps & { onEdit: () => void }) {
  const router = useRouter();
  const open = useDialogStore((s) => s.open);
  const invalidate = useInvalidateLibrary();
  const has = (a: string) => entry.actions.includes(a);
  const run = async (fn: () => Promise<unknown>, done?: string) => {
    try {
      await fn();
      if (done) toast.success(done);
      invalidate();
    } catch (error) {
      toast.error(errorMessage(error, "Couldn’t do that."));
    }
  };
  const withPlaylist = async (then: (p: Awaited<ReturnType<typeof playlistsApi.get>>) => void) => {
    try {
      then(await playlistsApi.get(entry.id!));
    } catch (error) {
      toast.error(errorMessage(error, "Couldn’t open the playlist."));
    }
  };
  const href = entryHref(entry);
  // Every entry can be moved in custom order (the keyboard and menu alternatives to dragging).
  const up = canReorder ? moveTarget(items, entry.key, -1) : null;
  const down = canReorder ? moveTarget(items, entry.key, 1) : null;
  const rows: { id: string; label: string; onSelect: () => void; destructive?: boolean; separator?: boolean }[] = [];
  if (has("play")) rows.push({ id: "play", label: "Play", onSelect: () => void playEntry(entry) });
  if (has("shuffle")) rows.push({ id: "shuffle", label: "Shuffle", onSelect: () => void playEntry(entry, true) });
  if (has("open") && href) rows.push({ id: "open", label: "Open", onSelect: () => router.push(href) });
  if (has("pin")) rows.push({ id: "pin", label: "Pin to the top", separator: true, onSelect: () => void run(() => workspaceApi.pin(entry.key), `Pinned “${entry.title}”.`) });
  if (has("unpin")) rows.push({ id: "unpin", label: "Unpin", separator: true, onSelect: () => void run(() => workspaceApi.unpin(entry.key)) });
  if (canReorder) {
    if (up) rows.push({ id: "up", label: "Move up", onSelect: () => onMove(up) });
    if (down) rows.push({ id: "down", label: "Move down", onSelect: () => onMove(down) });
    if (has("move") && canNest(entry)) rows.push({ id: "folder", label: "Move to folder…", onSelect: () => onMoveToFolder(entry) });
    // Dividers sit at the top level, between unpinned entries.
    if (!entry.pinned && !entry.folder_id && entry.kind !== "divider") rows.push({ id: "divider", label: "Add divider below", onSelect: () => void run(() => workspaceApi.addDivider({ after: entry.key })) });
  }
  if (has("rename")) {
    rows.push({
      id: "rename",
      label: "Rename…",
      separator: true,
      onSelect: () => (entry.kind === "folder" ? open({ kind: "rename-folder", id: entry.id!, name: entry.title }) : void withPlaylist((p) => open({ kind: "edit-playlist", playlist: p }))),
    });
  }
  if (has("edit") && entry.kind !== "folder") {
    // Albums and artists open their metadata editor; playlists their details dialog.
    const edit = entry.kind === "album" || entry.kind === "artist" ? onEdit : () => void withPlaylist((p) => open({ kind: "edit-playlist", playlist: p }));
    rows.push({ id: "edit", label: "Edit details…", onSelect: edit });
  }
  if (has("share")) rows.push({ id: "share", label: "Share…", onSelect: () => void withPlaylist((p) => open({ kind: "share-playlist", playlist: p })) });
  if (has("duplicate")) rows.push({ id: "duplicate", label: "Duplicate", onSelect: () => void run(() => playlistsApi.duplicate(entry.id!), `Duplicated “${entry.title}”.`) });
  if (has("remove"))
    rows.push(
      entry.kind === "divider"
        ? { id: "remove", label: "Remove divider", separator: true, onSelect: () => void run(() => workspaceApi.removeItem(entry.key)) }
        : { id: "remove", label: "Remove from Your Library", separator: true, onSelect: () => onRemove(entry) },
    );
  if (has("delete")) {
    rows.push({
      id: "delete",
      label: entry.kind === "folder" ? "Delete folder…" : "Delete playlist…",
      destructive: true,
      onSelect: () => open(entry.kind === "folder" ? { kind: "delete-folder", id: entry.id!, name: entry.title } : { kind: "delete-playlist", id: entry.id!, name: entry.title, navigateAway: false }),
    });
  }
  return rows;
}

/**
 * An entry's actions: a dropdown (a bottom sheet on phones). Also used by the simple sidebar. With `hiddenTrigger`
 * (the collapsed sidebar) there is no visible button: right-click or the context-menu key opens it on the row.
 */
export function EntryMenu(props: MenuProps & { open: boolean; onOpenChange: (o: boolean) => void; narrow: boolean; hiddenTrigger?: boolean }) {
  const [editing, setEditing] = useState(false);
  const rows = useEntryActions({ ...props, onEdit: () => setEditing(true) });
  const { entry, open, onOpenChange, narrow, hiddenTrigger } = props;
  const editor =
    editing && entry.id ? (
      entry.kind === "album" ? (
        <AlbumEditorDialog album={{ id: entry.id, title: entry.title }} open onOpenChange={setEditing} />
      ) : entry.kind === "artist" ? (
        <ArtistEditorDialog artist={{ id: entry.id, name: entry.title }} open onOpenChange={setEditing} />
      ) : null
    ) : null;
  if (narrow) {
    return (
      <>
        {!hiddenTrigger && (
          <Button size="icon-sm" variant="ghost" aria-label={`Actions for ${entry.title}`} onClick={() => onOpenChange(true)} className="shrink-0">
            <MoreHorizontal aria-hidden />
          </Button>
        )}
        <Sheet open={open} onOpenChange={onOpenChange}>
          <SheetContent side="bottom" className="max-h-[80dvh] gap-1 overflow-y-auto rounded-t-2xl p-3 pb-safe" data-testid="library-sheet">
            <SheetHeader className="p-2">
              <SheetTitle className="truncate">{entry.title}</SheetTitle>
              <SheetDescription>{entrySubtitle(entry)}</SheetDescription>
            </SheetHeader>
            <ul className="grid">
              {rows.map((r) => (
                <li key={r.id}>
                  <button
                    type="button"
                    className={cn("flex min-h-11 w-full items-center rounded-lg px-3 text-left text-sm outline-none hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring", r.destructive && "text-destructive")}
                    onClick={() => {
                      onOpenChange(false);
                      r.onSelect();
                    }}
                  >
                    {r.label}
                  </button>
                </li>
              ))}
            </ul>
          </SheetContent>
        </Sheet>
        {editor}
      </>
    );
  }
  return (
    <>
      <DropdownMenu open={open} onOpenChange={onOpenChange}>
        <DropdownMenuTrigger asChild>
          {hiddenTrigger ? (
            <span aria-hidden className="pointer-events-none absolute inset-0" data-testid="library-menu-anchor" />
          ) : (
            <Button size="icon-xs" variant="ghost" aria-label={`Actions for ${entry.title}`} className="shrink-0 opacity-0 group-hover:opacity-100 group-focus-visible:opacity-100 group-has-[:focus-visible]:opacity-100 pointer-coarse:opacity-100 data-[state=open]:opacity-100">
              <MoreHorizontal aria-hidden />
            </Button>
          )}
        </DropdownMenuTrigger>
        <DropdownMenuContent align="start" side={hiddenTrigger ? "right" : undefined} className="w-56">
          {hiddenTrigger && <DropdownMenuLabel className="truncate">{entry.title}</DropdownMenuLabel>}
          {rows.map((r, i) => (
            <div key={r.id}>
              {r.separator && i > 0 && <DropdownMenuSeparator />}
              <DropdownMenuItem variant={r.destructive ? "destructive" : "default"} onSelect={r.onSelect}>
                {r.label}
              </DropdownMenuItem>
            </div>
          ))}
        </DropdownMenuContent>
      </DropdownMenu>
      {editor}
    </>
  );
}

/** "Remove from Your Library", confirmed, with what it means for this kind of entry. */
export function RemoveEntryDialog({ entry, onClose }: { entry: LibraryEntry | null; onClose: () => void }) {
  const queryClient = useQueryClient();
  const invalidate = useInvalidateLibrary();
  return (
    <ConfirmDialog
      open={Boolean(entry)}
      onOpenChange={(o) => !o && onClose()}
      title={`Remove “${entry?.title ?? ""}” from Your Library?`}
      description={entry ? removeText(entry) : ""}
      confirmLabel="Remove"
      onConfirm={async () => {
        if (!entry) return;
        try {
          await workspaceApi.removeItem(entry.key);
          toast.success(`Removed “${entry.title}” from Your Library.`);
          invalidate();
          if (entry.kind === "blend" && entry.id) void queryClient.invalidateQueries({ queryKey: blendKeys.detail(entry.id) }); // its page offers it again
        } catch (error) {
          toast.error(errorMessage(error, "Couldn’t remove it."));
          throw error;
        }
      }}
    />
  );
}

function MoveToFolderDialog({ entry, items, onClose, onMove }: { entry: LibraryEntry; items: LibraryEntry[]; onClose: () => void; onMove: (folderId: string | null) => void }) {
  const choices = folderChoices(items, entry.key);
  return (
    <Sheet open onOpenChange={(o) => !o && onClose()}>
      <SheetContent side="right" className="gap-2 p-4 sm:max-w-sm" data-testid="move-to-folder">
        <SheetHeader className="p-0">
          <SheetTitle>Move “{entry.title}”</SheetTitle>
          <SheetDescription>Choose a folder, or the top level.</SheetDescription>
        </SheetHeader>
        <ul className="grid gap-1">
          {[{ key: "top", id: null as string | null, title: "Top level" }, ...choices.map((f) => ({ key: f.key, id: f.id, title: f.title }))].map((c) => (
            <li key={c.key}>
              <Button
                variant={(entry.folder_id ?? null) === c.id ? "secondary" : "ghost"}
                className="w-full justify-start"
                disabled={(entry.folder_id ?? null) === c.id}
                onClick={() => {
                  onMove(c.id);
                  onClose();
                }}
              >
                <FolderInput aria-hidden /> {c.title}
              </Button>
            </li>
          ))}
        </ul>
      </SheetContent>
    </Sheet>
  );
}

/** Recently played collections (playlists, albums, artists, Liked Songs), in a section that opens and closes. */
function RecentlyPlayed({ open, onToggle, narrow }: { open: boolean; onToggle: () => void; narrow: boolean }) {
  const pathname = usePathname();
  const recent = useQuery({ queryKey: RECENT_KEY, queryFn: () => workspaceApi.recent(6), staleTime: 60_000 });
  const [menuKey, setMenuKey] = useState<string | null>(null);
  const items = recent.data?.items ?? [];
  if (recent.isPending || recent.isError || items.length === 0) return null;
  return (
    <section aria-labelledby="library-recent-title" className="mt-3 border-t border-sidebar-border pt-2" data-testid="library-recent">
      <h3 id="library-recent-title" className="px-1">
        <button
          type="button"
          aria-expanded={open}
          aria-controls="library-recent-list"
          onClick={onToggle}
          className="flex w-full items-center gap-1.5 rounded-md px-1.5 py-1 text-xs font-semibold text-muted-foreground outline-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring"
        >
          <ChevronRight className={cn("size-3.5 transition-transform motion-reduce:transition-none", open && "rotate-90")} aria-hidden />
          <History className="size-3.5" aria-hidden /> Recently played
        </button>
      </h3>
      {open && (
        <ul id="library-recent-list" className="grid gap-px pt-1">
          {items.map((entry) => {
            const href = entryHref(entry);
            const key = `recent:${entry.key}`;
            return (
              <li
                key={entry.key}
                className={cn("group relative flex min-w-0 items-center gap-1 rounded-lg pr-1 hover:bg-accent/60", href !== null && pathname === href && "bg-accent")}
                onContextMenu={(e) => {
                  e.preventDefault();
                  setMenuKey(key);
                }}
                data-testid="library-recent-item"
              >
                {href && (
                  <Link
                    href={href}
                    className="flex min-w-0 flex-1 items-center gap-2.5 rounded-lg p-1.5 outline-none focus-visible:ring-2 focus-visible:ring-ring"
                    onKeyDown={(e) => {
                      if (e.key === "ContextMenu" || (e.shiftKey && e.key === "F10")) {
                        e.preventDefault();
                        setMenuKey(key);
                      }
                    }}
                  >
                    <EntryArt entry={entry} size="sm" />
                    <span className="grid min-w-0 flex-1">
                      <span className="truncate text-sm font-medium">{entry.title}</span>
                      <span className="truncate text-xs text-muted-foreground">{[entrySubtitle(entry), entry.last_played_at ? formatRelativeTime(entry.last_played_at) : null].filter(Boolean).join(" · ")}</span>
                    </span>
                  </Link>
                )}
                <EntryMenu entry={entry} items={[]} canReorder={false} onMove={() => undefined} onRemove={() => undefined} onMoveToFolder={() => undefined} open={menuKey === key} onOpenChange={(o) => setMenuKey(o ? key : null)} narrow={narrow} />
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}

/** "Your Library": pinned first, folders that open, custom order by drag-and-drop or the keyboard. */
export function LibrarySidebar({ variant = "sidebar", className }: { variant?: "sidebar" | "page"; className?: string }) {
  const router = useRouter();
  const pathname = usePathname();
  const queryClient = useQueryClient();
  const { layout, update } = useLayout();
  const panels = usePanels();
  const savePanel = useSavePanel();
  const narrow = useMediaQuery("(max-width: 767px)");
  const openDialog = useDialogStore((s) => s.open);
  const canCreate = useCanCreatePlaylists();
  const user = useCurrentUser();
  const canImport = hasPermission(user, "imports.create");
  const canLike = hasPermission(user, "library.stream");
  const canBlend = hasPermission(user, "blend.use"); // Phase 42: "Create Blend" (the page says so when Blend is off)
  const playlistsVersion = usePlaylistsIndex().dataUpdatedAt;
  const offline = useOfflineStore((s) => s.collections);
  // What's playing came from this entry (like Spotify): its name is highlighted, with a speaker while it plays.
  const playingKey = usePlayerStore((s) => (s.queue.length > 0 ? contextKey(s.context) : null));
  const isPlaying = usePlayerStore((s) => s.isPlaying);
  const filter: LibraryFilter = panels.library?.filter ?? "all";
  const sort: LibrarySort = panels.library?.sort ?? "custom";
  const recentOpen = panels.library?.recent_open ?? true;
  const expanded = useMemo(() => new Set(panels.library?.expanded_folders ?? []), [panels.library?.expanded_folders]);
  const [q, setQ] = useState("");
  const [debounced, setDebounced] = useState("");
  const [searchOpen, setSearchOpen] = useState(false);
  const [menuKey, setMenuKey] = useState<string | null>(null);
  const [removing, setRemoving] = useState<LibraryEntry | null>(null);
  const [moving, setMoving] = useState<LibraryEntry | null>(null);
  const [shortcut, setShortcut] = useState(false);
  const [editOrder, setEditOrder] = useState(false);
  const [dragKey, setDragKey] = useState<string | null>(null);
  // The dragged entry for the drop logic, set at once (the state only dims the row, a frame later).
  const dragRef = useRef<string | null>(null);
  const pendingMoves = useRef(0);
  const [dropHint, setDropHint] = useState<{ key: string; where: DropWhere } | null>(null);
  const [pinHint, setPinHint] = useState(false);
  const resize = useSidebarResize();
  const invalidate = useInvalidateLibrary();
  const filterRow = useWheelScrollX<HTMLDivElement>();
  useEffect(() => {
    const t = window.setTimeout(() => setDebounced(q.trim()), 250);
    return () => window.clearTimeout(t);
  }, [q]);
  useEffect(() => {
    void queryClient.invalidateQueries({ queryKey: LIBRARY_KEY });
  }, [playlistsVersion, queryClient]);
  const library = useLibraryEntries(filter, sort, debounced);
  const offlineKeys = useMemo(() => new Set(offline.map((c) => (c.kind === "liked" ? "liked" : `${c.kind}:${c.id}`))), [offline]);
  const all = useMemo(() => library.data?.items ?? [], [library.data]);
  const items = filter === "downloads" ? filterDownloads(all, offlineKeys) : all;
  const tree = useMemo(() => (sort === "custom" && !debounced ? buildTree(items) : items.map((entry) => ({ entry, depth: 0, children: [] }))), [items, sort, debounced]);
  const rows = visibleRows(tree, expanded);
  const canReorder = sort === "custom" && !debounced && filter === "all";
  const page = variant === "page";
  const mode = page ? "expanded" : layout.left.mode;
  const view = page ? (layout.left.view === "grid" ? "grid" : "detailed") : layout.left.view;
  const collapsed = mode === "collapsed";
  const detailed = view === "detailed" || mode === "expanded";
  const dragged = dragKey ? (all.find((x) => x.key === dragKey) ?? null) : null;
  const draggedEntry = () => (dragRef.current ? (all.find((x) => x.key === dragRef.current) ?? null) : null);
  const libraryKey = useMemo(() => [...LIBRARY_KEY, filter, sort, debounced] as const, [filter, sort, debounced]);

  const setPanel = (body: { filter?: LibraryFilter; sort?: LibrarySort; expanded_folders?: string[]; recent_open?: boolean }) => savePanel.mutate({ panel: "library", body });
  // Moves show at once; the library is fetched again once every move sent has been answered.
  const move = async (body: LibraryMove) => {
    pendingMoves.current += 1;
    await queryClient.cancelQueries({ queryKey: libraryKey });
    queryClient.setQueryData<{ filter: LibraryFilter; sort: LibrarySort; items: LibraryEntry[] }>(libraryKey, (page) => (page ? { ...page, items: applyMove(page.items, body) } : page));
    try {
      await workspaceApi.move(body);
    } catch (error) {
      toast.error(errorMessage(error, "Couldn’t move that."));
    } finally {
      pendingMoves.current -= 1;
      if (pendingMoves.current === 0) invalidate();
    }
  };
  const addDivider = async () => {
    // Dividers live in your own order with everything shown: switch to it so the new one is visible.
    if (!canReorder) {
      setQ("");
      setPanel({ filter: "all", sort: "custom" });
    }
    try {
      await workspaceApi.addDivider();
      invalidate();
      if (!canReorder) toast.success("Added a divider at the top. Showing your own order, where dividers are.");
    } catch (error) {
      toast.error(errorMessage(error, "Couldn’t add a divider."));
    }
  };
  const toggleFolder = (id: string) => {
    const next = new Set(expanded);
    if (next.has(id)) next.delete(id);
    else next.add(id);
    // The server keeps folder ids (UUIDs); anything else would be refused.
    setPanel({ expanded_folders: [...next].filter((x) => /^[0-9a-f-]{36}$/i.test(x)) });
  };

  // --- drag and drop ---
  const onDragStart = (e: DragEvent, entry: LibraryEntry) => {
    e.dataTransfer.setData(DRAG_ENTRY, entry.key);
    e.dataTransfer.effectAllowed = "move";
    dragRef.current = entry.key;
    // Changing the dragged row while the browser takes its picture can cancel the drag (Chrome): dim it next frame.
    window.requestAnimationFrame(() => setDragKey(dragRef.current));
  };
  const endDrag = () => {
    dragRef.current = null;
    setDragKey(null);
    setDropHint(null);
    setPinHint(false);
  };
  // Only a different place re-renders the list (dragover fires many times a second).
  const showHint = (key: string, where: DropWhere) => setDropHint((h) => (h?.key === key && h.where === where ? h : { key, where }));
  const dropWhere = (e: DragEvent, entry: LibraryEntry, source: LibraryEntry | null): DropWhere => {
    const rect = (e.currentTarget as HTMLElement).getBoundingClientRect();
    const y = (e.clientY - rect.top) / rect.height;
    if (entry.kind === "folder" && entry.is_owner && source && canNest(source) && y > 0.25 && y < 0.75) return "inside";
    return y < 0.5 ? "before" : "after";
  };
  const takesTracks = (entry: LibraryEntry) => (entry.kind === "playlist" && entry.id !== null) || (entry.kind === "liked" && canLike);
  const onDragOver = (e: DragEvent, entry: LibraryEntry) => {
    const types = e.dataTransfer.types;
    if (types.includes(DRAG_ENTRY)) {
      const source = draggedEntry();
      if (!canReorder || !source) return;
      const where = dropWhere(e, entry, source);
      if (dropMove(source, entry, where)) {
        e.preventDefault();
        e.dataTransfer.dropEffect = "move";
        showHint(entry.key, where);
      } else setDropHint((h) => (h === null ? h : null));
    } else if ((types.includes(DRAG_TRACKS) || types.includes(DRAG_ALBUM)) && takesTracks(entry)) {
      e.preventDefault();
      showHint(entry.key, "inside");
    }
  };
  // Moving between a row's own parts isn't leaving it.
  const onDragLeave = (e: DragEvent) => {
    if (e.relatedTarget instanceof Node && (e.currentTarget as Node).contains(e.relatedTarget)) return;
    setDropHint(null);
  };
  const addToLiked = async (tracks: string[] | null, album: string | null) => {
    try {
      const result = await workspaceApi.like(tracks ? { track_ids: tracks } : { album_id: album! });
      if (tracks) for (const id of tracks) useLikesStore.getState().setTrack(id, true);
      toast.success(result.added ? `Added ${result.added} to Liked Songs.` : "Already in Liked Songs.");
      void queryClient.invalidateQueries({ queryKey: queryKeys.likedTracks });
      invalidate();
    } catch (error) {
      toast.error(errorMessage(error, "Couldn’t add to Liked Songs."));
    }
  };
  const onDrop = async (e: DragEvent, entry: LibraryEntry) => {
    e.preventDefault();
    const source = draggedEntry();
    const where = dropWhere(e, entry, source);
    endDrag();
    if (e.dataTransfer.getData(DRAG_ENTRY)) {
      const body = source ? dropMove(source, entry, where) : null;
      if (body) void move(body);
      return;
    }
    const tracks = e.dataTransfer.getData(DRAG_TRACKS);
    const album = e.dataTransfer.getData(DRAG_ALBUM);
    if (!tracks && !album) return;
    if (entry.kind === "liked" && canLike) return void addToLiked(tracks ? (JSON.parse(tracks) as string[]) : null, album || null);
    if (entry.kind === "playlist" && entry.id) {
      try {
        const result = await playlistsApi.addTracks(entry.id, tracks ? { track_ids: JSON.parse(tracks) as string[] } : { album_id: album });
        toast.success(`Added ${result.added ?? ""} to “${entry.title}”.`.replace("Added  to", "Added to"));
        void queryClient.invalidateQueries({ queryKey: queryKeys.playlist(entry.id) });
      } catch (error) {
        toast.error(errorMessage(error, `Couldn’t add to “${entry.title}”.`));
      }
    }
  };

  const keyOnRow = (e: KeyboardEvent, entry: LibraryEntry) => {
    if (e.key === "ContextMenu" || (e.shiftKey && e.key === "F10")) {
      e.preventDefault();
      setMenuKey(entry.key);
    } else if (e.altKey && (e.key === "ArrowUp" || e.key === "ArrowDown") && canReorder) {
      e.preventDefault();
      const target = moveTarget(all, entry.key, e.key === "ArrowUp" ? -1 : 1);
      if (target) void move(target);
    }
  };

  // What + offers, and right-clicking the list outside an entry: things to create, then things to bring in.
  const createGroups: { id: string; label: string; icon: ComponentType<{ "aria-hidden"?: boolean }>; onSelect: () => void }[][] = [
    [
      ...(canCreate
        ? [
            { id: "playlist", label: "Create playlist", icon: ListMusic, onSelect: () => openDialog({ kind: "create-playlist", folderId: null, seed: null }) },
            { id: "smart", label: "Create smart playlist", icon: Sparkles, onSelect: () => router.push("/smart-playlists/new") },
            { id: "folder", label: "Create playlist folder", icon: FolderPlus, onSelect: () => openDialog({ kind: "create-folder", parentId: null }) },
          ]
        : []),
      ...(canBlend ? [{ id: "blend", label: "Create Blend", icon: Blend, onSelect: () => router.push("/blends/new") }] : []),
      { id: "divider", label: "Add divider", icon: SeparatorHorizontal, onSelect: () => void addDivider() },
    ],
    [
      { id: "import", label: "Import playlist", icon: Import, onSelect: () => router.push("/imports") },
      { id: "subscribe", label: "Subscribe to an external playlist", icon: Rss, onSelect: () => router.push("/imports?tab=subscriptions") },
      { id: "shortcut", label: "Add library shortcut…", icon: Bookmark, onSelect: () => setShortcut(true) },
      ...(canImport ? [{ id: "compilation", label: "Import compilation", icon: Library, onSelect: () => router.push("/compilations?new=1") }] : []),
    ],
  ];

  const plusMenu = (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button size="icon-sm" variant="ghost" className="rounded-full bg-accent/60 hover:bg-accent" aria-label="Create or add to Your Library" data-testid="library-plus">
          <Plus aria-hidden />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align={collapsed ? "start" : "end"} className="w-64">
        {createGroups.map((group, g) => (
          <div key={g}>
            {g > 0 && <DropdownMenuSeparator />}
            {group.map(({ id, label, icon: Icon, onSelect }) => (
              <DropdownMenuItem key={id} onSelect={onSelect}>
                <Icon aria-hidden /> {label}
              </DropdownMenuItem>
            ))}
          </div>
        ))}
      </DropdownMenuContent>
    </DropdownMenu>
  );

  const displayMenu = !page && (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button size="icon-sm" variant="ghost" aria-label="Library size and view" data-testid="library-display">
          <Columns2 aria-hidden />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="w-52">
        <DropdownMenuLabel>Size</DropdownMenuLabel>
        <DropdownMenuRadioGroup value={layout.left.mode} onValueChange={(v) => update({ left: { mode: v as typeof layout.left.mode, width: { collapsed: 72, compact: 240, standard: 300, expanded: 440 }[v as "compact"] } }, { delay: 0 })}>
          <DropdownMenuRadioItem value="collapsed">Icons only</DropdownMenuRadioItem>
          <DropdownMenuRadioItem value="compact">Compact</DropdownMenuRadioItem>
          <DropdownMenuRadioItem value="standard">Standard</DropdownMenuRadioItem>
          <DropdownMenuRadioItem value="expanded">Expanded</DropdownMenuRadioItem>
        </DropdownMenuRadioGroup>
        <DropdownMenuSeparator />
        <DropdownMenuLabel>View</DropdownMenuLabel>
        <DropdownMenuRadioGroup value={layout.left.view} onValueChange={(v) => update({ left: { view: v as typeof layout.left.view } }, { delay: 0 })}>
          <DropdownMenuRadioItem value="list">List</DropdownMenuRadioItem>
          <DropdownMenuRadioItem value="detailed">Detailed</DropdownMenuRadioItem>
          <DropdownMenuRadioItem value="grid">Grid</DropdownMenuRadioItem>
        </DropdownMenuRadioGroup>
      </DropdownMenuContent>
    </DropdownMenu>
  );

  const shownWidth = resize.width;
  const showPinZone = Boolean(dragged && !dragged.pinned && canReorder);
  return (
    <aside
      aria-label="Your Library"
      className={cn("relative isolate flex min-h-0 shrink-0 flex-col bg-sidebar", !page && "border-r border-sidebar-border", className)}
      style={page ? undefined : { width: collapsed ? 72 : shownWidth }}
      data-testid="library-sidebar"
      data-mode={mode}
      data-app-sidebar={page ? undefined : ""}
    >
      {!page && <ThemeAreaBackground area="sidebar" />}
      <div className={cn("flex items-center gap-1 px-3 pt-3 pb-2", collapsed && "flex-col")}>
        {!page && (
          <Button
            size="icon-sm"
            variant="ghost"
            aria-label={collapsed ? "Expand Your Library" : "Collapse Your Library"}
            onClick={() => update({ left: collapsed ? { mode: "standard", width: 300 } : { mode: "collapsed", width: 72 } }, { delay: 0 })}
            data-testid="library-collapse"
          >
            {collapsed ? <PanelLeftOpen aria-hidden /> : <PanelLeftClose aria-hidden />}
          </Button>
        )}
        {!collapsed &&
          (page ? (
            <h1 className="min-w-0 flex-1 text-2xl font-semibold tracking-tight">Your Library</h1>
          ) : (
            <h2 className="min-w-0 flex-1 truncate text-sm font-semibold">
              <Link href="/your-library" className="rounded-sm hover:underline">
                Your Library
              </Link>
            </h2>
          ))}
        {plusMenu}
        {!collapsed && displayMenu}
        {page && narrow && canReorder && (
          <Button size="sm" variant={editOrder ? "secondary" : "ghost"} onClick={() => setEditOrder((v) => !v)} aria-pressed={editOrder}>
            {editOrder ? "Done" : "Edit order"}
          </Button>
        )}
      </div>
      {!collapsed && (
        <>
          <div ref={filterRow} className="scrollbar-none flex gap-1.5 overflow-x-auto px-3 pb-2" role="group" aria-label="Show">
            {FILTERS.map((f) => (
              <button
                key={f.value}
                type="button"
                aria-pressed={filter === f.value}
                onClick={() => setPanel({ filter: f.value })}
                className={cn(
                  "shrink-0 rounded-full border px-3 py-1 text-xs font-medium outline-none transition-colors focus-visible:ring-2 focus-visible:ring-ring",
                  filter === f.value ? "border-foreground bg-foreground text-background" : "bg-accent/40 hover:bg-accent",
                )}
                data-testid={`library-filter-${f.value}`}
              >
                {f.label}
              </button>
            ))}
          </div>
          <div className="flex items-center gap-1 px-3 pb-2">
            {searchOpen || q ? (
              <div className="relative min-w-0 flex-1">
                <Search className="pointer-events-none absolute top-1/2 left-2 size-3.5 -translate-y-1/2 text-muted-foreground" aria-hidden />
                <Input autoFocus value={q} onChange={(e) => setQ(e.target.value)} onBlur={() => !q && setSearchOpen(false)} placeholder="Search in Your Library" aria-label="Search in Your Library" className="h-8 pl-7 text-sm" />
              </div>
            ) : (
              <Button size="icon-sm" variant="ghost" aria-label="Search in Your Library" onClick={() => setSearchOpen(true)}>
                <Search aria-hidden />
              </Button>
            )}
            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <Button size="sm" variant="ghost" className="ml-auto text-xs" aria-label={`Sort: ${SORTS.find((s) => s.value === sort)?.label}`} data-testid="library-sort">
                  {SORTS.find((s) => s.value === sort)?.label}
                </Button>
              </DropdownMenuTrigger>
              <DropdownMenuContent align="end">
                <DropdownMenuLabel>Sort by</DropdownMenuLabel>
                <DropdownMenuRadioGroup value={sort} onValueChange={(v) => setPanel({ sort: v as LibrarySort })}>
                  {SORTS.map((s) => (
                    <DropdownMenuRadioItem key={s.value} value={s.value}>
                      {s.label}
                    </DropdownMenuRadioItem>
                  ))}
                </DropdownMenuRadioGroup>
              </DropdownMenuContent>
            </DropdownMenu>
          </div>
        </>
      )}
      <ContextMenu>
        {/* Right-clicking the list outside an entry offers what + does (entries open their own menu). Not on touch
            screens, where a long press would open it over an entry's own menu. */}
        <ContextMenuTrigger asChild disabled={narrow}>
      <nav aria-label="Your Library items" className="scrollbar-thin min-h-0 flex-1 overflow-y-auto px-2 pb-3" data-testid="sidebar-playlists">
        {library.isPending ? (
          <div className="grid gap-2 p-1">
            {[0, 1, 2, 3].map((i) => (
              <Skeleton key={i} className="h-11" />
            ))}
          </div>
        ) : library.isError ? (
          <ErrorState error={library.error} title="Couldn’t load Your Library" onRetry={() => void library.refetch()} />
        ) : rows.length === 0 ? (
          !collapsed && (
            <p className="p-3 text-sm text-muted-foreground">
              {debounced ? "Nothing matches." : filter === "downloads" ? "Nothing saved on this device yet." : "Nothing here yet. Use + to create a playlist or add a shortcut."}
            </p>
          )
        ) : (
          <ul className={cn(view === "grid" && !collapsed ? "grid grid-cols-[repeat(auto-fill,minmax(7.5rem,1fr))] gap-3 p-1" : "grid gap-px")} data-testid="library-items">
            {rows.map(({ entry, depth }) => {
              const href = entryHref(entry);
              const active = href !== null && pathname === href;
              const folder = entry.kind === "folder";
              const isOpen = expanded.has(folderPanelId(entry));
              const hint = dropHint?.key === entry.key ? dropHint.where : null;
              // Every entry can be dragged in custom order; folders take only your own playlists and folders.
              const draggable = canReorder && !narrow;
              const shared = (entry.kind === "playlist" || entry.kind === "smart_playlist") && !entry.is_owner;
              const label = entry.title;
              const details = detailed && view !== "grid" ? entryDetails(entry) : [];
              const nowPlaying = playingKey === entry.key;
              const drag = {
                draggable,
                onDragStart: (e: DragEvent) => onDragStart(e, entry),
                onDragEnd: endDrag,
                onDragOver: (e: DragEvent) => onDragOver(e, entry),
                onDragLeave,
                onDrop: (e: DragEvent) => void onDrop(e, entry),
                onContextMenu: (e: React.MouseEvent) => {
                  e.preventDefault();
                  setMenuKey(entry.key);
                },
              };
              if (entry.kind === "divider") {
                return (
                  <li
                    key={entry.key}
                    className={cn("group relative flex min-h-7 min-w-0 items-center gap-1 rounded-lg pr-1", view === "grid" && !collapsed && "col-span-full", dragKey === entry.key && "opacity-50", draggable && "cursor-grab active:cursor-grabbing")}
                    {...drag}
                    data-testid="library-divider"
                    data-key={entry.key}
                  >
                    {hint === "before" && <span aria-hidden className="absolute inset-x-1 top-0 h-0.5 rounded bg-brand" />}
                    {hint === "after" && <span aria-hidden className="absolute inset-x-1 bottom-0 h-0.5 rounded bg-brand" />}
                    <div role="separator" aria-label="Divider" className={cn("h-px flex-1 bg-sidebar-border", collapsed ? "mx-3" : "mx-2")} />
                    {editOrder && canReorder && (
                      <span className="flex shrink-0 gap-0.5">
                        <Button size="icon-sm" variant="ghost" aria-label="Move divider up" disabled={!moveTarget(all, entry.key, -1)} onClick={() => void move(moveTarget(all, entry.key, -1)!)}>
                          <ArrowUp aria-hidden />
                        </Button>
                        <Button size="icon-sm" variant="ghost" aria-label="Move divider down" disabled={!moveTarget(all, entry.key, 1)} onClick={() => void move(moveTarget(all, entry.key, 1)!)}>
                          <ArrowDown aria-hidden />
                        </Button>
                      </span>
                    )}
                    <EntryMenu
                      entry={entry}
                      items={all}
                      canReorder={canReorder}
                      onMove={(b) => void move(b)}
                      onRemove={setRemoving}
                      onMoveToFolder={setMoving}
                      open={menuKey === entry.key}
                      onOpenChange={(o) => setMenuKey(o ? entry.key : null)}
                      narrow={narrow}
                      hiddenTrigger={collapsed}
                    />
                  </li>
                );
              }
              return (
                <li
                  key={entry.key}
                  className={cn(
                    "group relative flex min-w-0 items-center gap-1 rounded-lg",
                    view === "grid" && !collapsed ? "flex-col items-stretch p-1.5 hover:bg-accent/60" : "pr-1 hover:bg-accent/60",
                    active && "bg-accent",
                    hint === "inside" && "ring-2 ring-brand",
                    dragKey === entry.key && "opacity-50",
                  )}
                  style={view !== "grid" && !collapsed ? { paddingLeft: depth * 14 } : undefined}
                  {...drag}
                  data-testid="library-item"
                  data-key={entry.key}
                  data-shared={shared || undefined}
                >
                  {hint === "before" && <span aria-hidden className="absolute inset-x-1 top-0 h-0.5 rounded bg-brand" />}
                  {hint === "after" && <span aria-hidden className="absolute inset-x-1 bottom-0 h-0.5 rounded bg-brand" />}
                  {folder && !collapsed && view !== "grid" && (
                    <button
                      type="button"
                      className="grid size-6 shrink-0 place-items-center rounded text-muted-foreground outline-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring"
                      aria-expanded={isOpen}
                      aria-label={`${isOpen ? "Close" : "Open"} folder ${label}`}
                      onClick={() => toggleFolder(folderPanelId(entry))}
                    >
                      <ChevronRight className={cn("size-4 transition-transform motion-reduce:transition-none", isOpen && "rotate-90")} aria-hidden />
                    </button>
                  )}
                  {(() => {
                    const content = (
                      <>
                        <EntryArt entry={entry} size={view === "grid" && !collapsed ? "lg" : detailed ? "md" : "sm"} />
                        {collapsed && nowPlaying && isPlaying && (
                          <span className="absolute right-1.5 bottom-1.5 grid size-4 place-items-center rounded-full bg-sidebar text-brand shadow-sm" data-testid="library-now-playing">
                            <Volume2 className="size-3" aria-hidden />
                          </span>
                        )}
                        {!collapsed && (
                          <span className="grid min-w-0 flex-1">
                            <span className="flex min-w-0 items-center gap-1 truncate text-sm font-medium">
                              {entry.pinned && <Pin className="size-3 shrink-0 rotate-45 fill-current text-brand-text" aria-label="Pinned" />}
                              <span className={cn("truncate", nowPlaying && "text-brand-text")} data-testid={shared ? "sidebar-shared-playlist" : undefined}>
                                {label}
                              </span>
                              {entry.followed && <UserCheck className="size-3 shrink-0 text-brand-text" aria-label="Following" data-testid="library-following" />}
                            </span>
                            <span className="truncate text-xs text-muted-foreground">{entrySubtitle(entry)}</span>
                            {details.length > 0 && (
                              <span className="truncate text-xs text-muted-foreground" data-testid="library-item-details">
                                {details.join(" · ")}
                              </span>
                            )}
                          </span>
                        )}
                      </>
                    );
                    const cls = cn("flex min-w-0 flex-1 items-center gap-2.5 rounded-lg p-1.5 outline-none focus-visible:ring-2 focus-visible:ring-ring", view === "grid" && !collapsed && "flex-col items-stretch", collapsed && "justify-center");
                    return href ? (
                      <Link href={href} className={cls} aria-label={collapsed ? label : undefined} title={collapsed ? label : undefined} aria-current={active ? "page" : undefined} onKeyDown={(e) => keyOnRow(e, entry)}>
                        {content}
                      </Link>
                    ) : (
                      <button type="button" className={cn(cls, "text-left")} aria-label={collapsed ? label : undefined} aria-expanded={folder ? isOpen : undefined} onClick={() => folder && toggleFolder(folderPanelId(entry))} onKeyDown={(e) => keyOnRow(e, entry)}>
                        {content}
                      </button>
                    );
                  })()}
                  {!collapsed && nowPlaying && isPlaying && (
                    <span role="img" aria-label="Now playing" className="shrink-0 px-1 text-brand" data-testid="library-now-playing">
                      <Volume2 className="size-4" aria-hidden />
                    </span>
                  )}
                  {editOrder && canReorder && (
                    <span className="flex shrink-0 gap-0.5">
                      <Button size="icon-sm" variant="ghost" aria-label={`Move ${label} up`} disabled={!moveTarget(all, entry.key, -1)} onClick={() => void move(moveTarget(all, entry.key, -1)!)}>
                        <ArrowUp aria-hidden />
                      </Button>
                      <Button size="icon-sm" variant="ghost" aria-label={`Move ${label} down`} disabled={!moveTarget(all, entry.key, 1)} onClick={() => void move(moveTarget(all, entry.key, 1)!)}>
                        <ArrowDown aria-hidden />
                      </Button>
                    </span>
                  )}
                  {entry.actions.length > 0 && (
                    <EntryMenu
                      entry={entry}
                      items={all}
                      canReorder={canReorder}
                      onMove={(b) => void move(b)}
                      onRemove={setRemoving}
                      onMoveToFolder={setMoving}
                      open={menuKey === entry.key}
                      onOpenChange={(o) => setMenuKey(o ? entry.key : null)}
                      narrow={narrow}
                      hiddenTrigger={collapsed}
                    />
                  )}
                </li>
              );
            })}
          </ul>
        )}
        {!collapsed && filter === "all" && !debounced && <RecentlyPlayed open={recentOpen} onToggle={() => setPanel({ recent_open: !recentOpen })} narrow={narrow} />}
        {/* After the list and sticky: showing it never moves the rows under the pointer while dragging. */}
        {showPinZone && (
          <div
            className={cn("sticky bottom-0 z-10 mx-1 mt-1 grid place-items-center rounded-lg border border-dashed bg-sidebar/95 px-2 py-2 text-xs text-muted-foreground shadow-sm backdrop-blur", pinHint && "border-brand bg-brand/10 text-foreground")}
            onDragOver={(e) => {
              e.preventDefault();
              setPinHint(true);
            }}
            onDragLeave={() => setPinHint(false)}
            onDrop={(e) => {
              e.preventDefault();
              const source = draggedEntry();
              const body = source ? pinMove(source, all) : null;
              endDrag();
              if (body) void move(body);
            }}
            data-testid="library-pin-zone"
          >
            <span className="flex items-center gap-1.5">
              <Pin className="size-3.5 rotate-45" aria-hidden /> {collapsed ? "Pin" : "Drop here to pin"}
            </span>
          </div>
        )}
      </nav>
        </ContextMenuTrigger>
        <ContextMenuContent className="w-64" data-testid="library-context-menu">
          {createGroups.map((group, g) => (
            <div key={g}>
              {g > 0 && <ContextMenuSeparator />}
              {group.map(({ id, label, icon: Icon, onSelect }) => (
                <ContextMenuItem key={id} onSelect={onSelect}>
                  <Icon aria-hidden /> {label}
                </ContextMenuItem>
              ))}
            </div>
          ))}
        </ContextMenuContent>
      </ContextMenu>
      {!page && !narrow && <SidebarResizeHandle label="Resize Your Library" width={shownWidth} handlers={resize.handlers} testId="library-resize" />}
      <RemoveEntryDialog entry={removing} onClose={() => setRemoving(null)} />
      {moving && <MoveToFolderDialog entry={moving} items={all} onClose={() => setMoving(null)} onMove={(folderId) => void move({ key: moving.key, folder_id: folderId })} />}
      {shortcut && <AddShortcutDialog onClose={() => setShortcut(false)} />}
    </aside>
  );
}
