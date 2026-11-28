"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { ChevronRight, Download, Folder, FolderPlus, Heart, ListMusic, ListPlus, Pencil, Plus, Rss, Share2, Sparkles, Trash2, Users } from "lucide-react";
import { useState, type ReactNode } from "react";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import {
  ContextMenu,
  ContextMenuContent,
  ContextMenuItem,
  ContextMenuSeparator,
  ContextMenuTrigger,
} from "@/components/ui/context-menu";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Skeleton } from "@/components/ui/skeleton";
import type { Playlist, PlaylistFolder } from "@/lib/api/types";
import { useCanCreatePlaylists, usePlaylistsIndex } from "@/lib/library/use-playlists";
import { groupPlaylists } from "@/lib/playlists/sharing";
import { safeStorage } from "@/lib/utils/safe-storage";
import { cn } from "@/lib/utils";
import { useDialogStore } from "@/stores/dialog-store";
import { useOfflineStore } from "@/stores/offline-store";

const MAX_FOLDER_DEPTH = 4;
const OPEN_KEY = "sonara.sidebar.folders";

function readOpenFolders(): Record<string, boolean> {
  try {
    return JSON.parse(safeStorage.getItem(OPEN_KEY) ?? "{}") as Record<string, boolean>;
  } catch {
    return {};
  }
}

const itemClass =
  "flex h-8 min-w-0 items-center gap-2.5 rounded-lg px-2 text-sm outline-none transition-colors duration-150 hover:bg-sidebar-accent focus-visible:ring-2 focus-visible:ring-ring";

function PlaylistLink({ playlist, depth }: { playlist: Playlist; depth: number }) {
  const pathname = usePathname();
  const open = useDialogStore((s) => s.open);
  const active = pathname === `/playlists/${playlist.id}`;
  const offline = useOfflineStore((s) => s.enabled && s.collections.some((c) => c.key === `playlist:${playlist.id}`));
  const link = (
    <Link
      href={`/playlists/${playlist.id}`}
      aria-current={active ? "page" : undefined}
      className={cn(itemClass, active ? "bg-sidebar-accent text-sidebar-foreground" : "text-sidebar-foreground/80")}
      style={{ paddingLeft: `${0.5 + depth * 0.85}rem` }}
    >
      {playlist.kind === "source_managed" ? (
        <Rss className="size-4 shrink-0 text-muted-foreground" aria-label="Synchronized" />
      ) : playlist.kind === "smart" ? (
        <Sparkles className="size-4 shrink-0 text-muted-foreground" aria-label="Smart playlist" />
      ) : playlist.collaborative ? (
        <Users className="size-4 shrink-0 text-muted-foreground" aria-label="Collaborative" />
      ) : (
        <ListMusic className="size-4 shrink-0 text-muted-foreground" aria-hidden />
      )}
      <span className="truncate">{playlist.name}</span>
      {offline && <Download className="ml-auto size-3.5 shrink-0 text-muted-foreground" aria-label="Available offline" />}
    </Link>
  );
  const canEdit = Boolean(playlist.access?.can_edit);
  const canShare = Boolean(playlist.access?.can_share);
  if (!canEdit && !canShare) return link;
  return (
    <ContextMenu>
      <ContextMenuTrigger asChild>{link}</ContextMenuTrigger>
      <ContextMenuContent className="w-48">
        {canEdit && (
          <ContextMenuItem onSelect={() => open({ kind: "edit-playlist", playlist })}>
            <Pencil aria-hidden /> Rename or edit…
          </ContextMenuItem>
        )}
        {canShare && (
          <ContextMenuItem onSelect={() => open({ kind: "share-playlist", playlist })}>
            <Share2 aria-hidden /> Share…
          </ContextMenuItem>
        )}
        {canEdit && (
          <>
            <ContextMenuSeparator />
            <ContextMenuItem variant="destructive" onSelect={() => open({ kind: "delete-playlist", id: playlist.id, name: playlist.name, navigateAway: false })}>
              <Trash2 aria-hidden /> Delete
            </ContextMenuItem>
          </>
        )}
      </ContextMenuContent>
    </ContextMenu>
  );
}

function FolderNode({
  folder,
  childrenOf,
  playlistsIn,
  depth,
  openState,
  setOpen,
}: {
  folder: PlaylistFolder;
  childrenOf: (id: string | null) => PlaylistFolder[];
  playlistsIn: (id: string | null) => Playlist[];
  depth: number;
  openState: Record<string, boolean>;
  setOpen: (id: string, open: boolean) => void;
}) {
  const openDialog = useDialogStore((s) => s.open);
  const canCreate = useCanCreatePlaylists();
  const open = openState[folder.id] ?? false;
  const subfolders = childrenOf(folder.id);
  const playlists = playlistsIn(folder.id);
  return (
    <Collapsible open={open} onOpenChange={(v) => setOpen(folder.id, v)}>
      <ContextMenu>
        <ContextMenuTrigger asChild>
          <CollapsibleTrigger className={cn(itemClass, "w-full text-sidebar-foreground/80")} style={{ paddingLeft: `${0.5 + depth * 0.85}rem` }}>
            <ChevronRight className={cn("size-3.5 shrink-0 text-muted-foreground transition-transform duration-150", open && "rotate-90")} aria-hidden />
            <Folder className="size-4 shrink-0 text-muted-foreground" aria-hidden />
            <span className="truncate">{folder.name}</span>
          </CollapsibleTrigger>
        </ContextMenuTrigger>
        <ContextMenuContent className="w-52">
          {canCreate && (
            <ContextMenuItem onSelect={() => openDialog({ kind: "create-playlist", folderId: folder.id, seed: null })}>
              <ListPlus aria-hidden /> New playlist here
            </ContextMenuItem>
          )}
          {canCreate && folder.depth < MAX_FOLDER_DEPTH - 1 && (
            <ContextMenuItem onSelect={() => openDialog({ kind: "create-folder", parentId: folder.id })}>
              <FolderPlus aria-hidden /> New folder inside
            </ContextMenuItem>
          )}
          <ContextMenuItem onSelect={() => openDialog({ kind: "rename-folder", id: folder.id, name: folder.name })}>
            <Pencil aria-hidden /> Rename
          </ContextMenuItem>
          <ContextMenuSeparator />
          <ContextMenuItem variant="destructive" onSelect={() => openDialog({ kind: "delete-folder", id: folder.id, name: folder.name })}>
            <Trash2 aria-hidden /> Delete folder
          </ContextMenuItem>
        </ContextMenuContent>
      </ContextMenu>
      <CollapsibleContent>
        <ul className="grid gap-0.5 pt-0.5">
          {subfolders.map((sub) => (
            <li key={sub.id}>
              <FolderNode folder={sub} childrenOf={childrenOf} playlistsIn={playlistsIn} depth={depth + 1} openState={openState} setOpen={setOpen} />
            </li>
          ))}
          {playlists.map((p) => (
            <li key={p.id}>
              <PlaylistLink playlist={p} depth={depth + 1} />
            </li>
          ))}
          {subfolders.length === 0 && playlists.length === 0 && (
            <li className="py-1 text-xs text-muted-foreground" style={{ paddingLeft: `${1.5 + (depth + 1) * 0.85}rem` }}>
              Empty folder
            </li>
          )}
        </ul>
      </CollapsibleContent>
    </Collapsible>
  );
}

function SectionHeading({ children, actions }: { children: ReactNode; actions?: ReactNode }) {
  return (
    <div className="flex items-center justify-between px-2">
      <h2 id="sidebar-playlists" className="text-[0.7rem] font-semibold uppercase tracking-[0.08em] text-muted-foreground">
        {children}
      </h2>
      {actions}
    </div>
  );
}

/** Sidebar "Playlists" section: Liked Songs, folders and playlists from GET /playlists. */
export function SidebarPlaylists() {
  const pathname = usePathname();
  const router = useRouter();
  const index = usePlaylistsIndex();
  const canCreate = useCanCreatePlaylists();
  const openDialog = useDialogStore((s) => s.open);
  const [openState, setOpenState] = useState<Record<string, boolean>>(readOpenFolders);
  const setOpen = (id: string, open: boolean) => {
    setOpenState((s) => {
      const next = { ...s, [id]: open };
      safeStorage.setItem(OPEN_KEY, JSON.stringify(next));
      return next;
    });
  };

  const folders = [...(index.data?.folders ?? [])].sort((a, b) => (a.position < b.position ? -1 : a.position > b.position ? 1 : 0));
  const { own, shared, others } = groupPlaylists(index.data?.playlists ?? []);
  const childrenOf = (id: string | null) => folders.filter((f) => f.parent_id === id);
  const playlistsIn = (id: string | null) => own.filter((p) => (p.folder_id ?? null) === id);

  return (
    <section aria-labelledby="sidebar-playlists" className="mt-6 grid gap-1.5" data-testid="sidebar-playlists">
      <SectionHeading
        actions={
          canCreate ? (
            <DropdownMenu>
              <DropdownMenuTrigger
                className="grid size-6 place-items-center rounded-md text-muted-foreground outline-none hover:bg-sidebar-accent hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring"
                aria-label="Create a playlist or folder"
              >
                <Plus className="size-4" aria-hidden />
              </DropdownMenuTrigger>
              <DropdownMenuContent align="end" className="w-44">
                <DropdownMenuItem onSelect={() => openDialog({ kind: "create-playlist", folderId: null, seed: null })}>
                  <ListPlus aria-hidden /> New playlist
                </DropdownMenuItem>
                <DropdownMenuItem onSelect={() => router.push("/smart-playlists/new")}>
                  <Sparkles aria-hidden /> New smart playlist
                </DropdownMenuItem>
                <DropdownMenuItem onSelect={() => openDialog({ kind: "create-folder", parentId: null })}>
                  <FolderPlus aria-hidden /> New folder
                </DropdownMenuItem>
              </DropdownMenuContent>
            </DropdownMenu>
          ) : undefined
        }
      >
        Playlists
      </SectionHeading>
      <ul className="grid gap-0.5">
        <li>
          <Link
            href="/liked"
            aria-current={pathname === "/liked" ? "page" : undefined}
            className={cn(itemClass, pathname === "/liked" ? "bg-sidebar-accent" : "text-sidebar-foreground/80")}
          >
            <span className="grid size-5 shrink-0 place-items-center rounded bg-brand/20 text-brand" aria-hidden>
              <Heart className="size-3" fill="currentColor" />
            </span>
            <span className="truncate">Liked Songs</span>
            {index.data && <span className="ml-auto text-xs tabular-nums text-muted-foreground">{index.data.liked_count}</span>}
          </Link>
        </li>
        {index.isPending ? (
          <li className="grid gap-1 px-2 pt-1" aria-hidden>
            <Skeleton className="h-6" />
            <Skeleton className="h-6 w-3/4" />
          </li>
        ) : index.isError ? (
          <li className="px-2 py-1 text-xs text-muted-foreground">
            Couldn’t load playlists.{" "}
            <button type="button" className="underline" onClick={() => void index.refetch()}>
              Retry
            </button>
          </li>
        ) : (
          <>
            {childrenOf(null).map((folder) => (
              <li key={folder.id}>
                <FolderNode folder={folder} childrenOf={childrenOf} playlistsIn={playlistsIn} depth={0} openState={openState} setOpen={setOpen} />
              </li>
            ))}
            {playlistsIn(null).map((p) => (
              <li key={p.id}>
                <PlaylistLink playlist={p} depth={0} />
              </li>
            ))}
            {own.length === 0 && folders.length === 0 && (
              <li className="px-2 py-1 text-xs leading-snug text-muted-foreground">
                {canCreate ? "No playlists yet. Use + to create one." : "No playlists yet."}
              </li>
            )}
            {shared.length > 0 && (
              <>
                <li className="px-2 pb-0.5 pt-3 text-[0.65rem] font-semibold uppercase tracking-[0.08em] text-muted-foreground" data-testid="sidebar-shared-heading">
                  Shared with you
                </li>
                {shared.map((p) => (
                  <li key={p.id} data-testid="sidebar-shared-playlist">
                    <PlaylistLink playlist={p} depth={0} />
                  </li>
                ))}
              </>
            )}
            {others.length > 0 && (
              <>
                <li className="px-2 pb-0.5 pt-3 text-[0.65rem] font-semibold uppercase tracking-[0.08em] text-muted-foreground">From others</li>
                {others.map((p) => (
                  <li key={p.id}>
                    <PlaylistLink playlist={p} depth={0} />
                  </li>
                ))}
              </>
            )}
          </>
        )}
      </ul>
    </section>
  );
}
