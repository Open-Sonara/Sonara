"use client";

import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useInfiniteQuery, useQuery, useQueryClient, type InfiniteData } from "@tanstack/react-query";
import { ArrowDownWideNarrow, ArrowUpNarrowWide, Blend, Copy, Download, Globe, ImageUp, Link2, ListMusic, Lock, LogOut, Merge, Pencil, Rss, Search, Share2, Trash2, Users } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { toast } from "sonner";
import { CollectionActions } from "@/components/library/collection-actions";
import type { MenuKit } from "@/components/library/menu-kit";
import { PlaySourceScope } from "@/components/library/play-source-scope";
import { PlaylistEntryList } from "@/components/playlists/playlist-entries";
import { PlaylistCover } from "@/components/playlists/playlist-grid";
import { ModuleSlot } from "@/components/modules/slots";
import { headerArt } from "@/lib/theme/header-art";
import { EditPlaylistDialog } from "@/components/playlists/playlist-dialogs";
import { PlaylistActivityPanel, PlaylistMembersPanel } from "@/components/playlists/playlist-social";
import { ShareDialog } from "@/components/playlists/share-dialog";
import { CoverDialog, MergeDialog } from "@/components/playlists/cover-merge-dialogs";
import { AddDownloadDialog } from "@/components/downloads/add-download-dialog";
import { OfflineBadge, OfflineToggle, syncCollection } from "@/components/offline/offline";
import { useOfflineStore } from "@/stores/offline-store";
import { Badge } from "@/components/ui/badge";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { personName, playlistAffordances, playlistBadges } from "@/lib/playlists/sharing";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { SelectField } from "@/components/ui/fields";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { EmptyState, ErrorState } from "@/components/ui/states";
import { genresApi, playlistsApi, subscriptionsApi } from "@/lib/api/endpoints";
import { useAuth } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { ApiTrack, ExportFormat, Paginated, Playlist, PlaylistEntry, PlaylistEntrySort } from "@/lib/api/types";
import { playTracks } from "@/lib/library/play";
import type { ReorderPlan } from "@/lib/library/reorder";
import { formatLongDuration, isPlayable, toPlayerTrack } from "@/lib/library/track-mapping";
import type { PlaySource } from "@/lib/player/types";
import { invalidatePlaylist } from "@/lib/library/use-playlists";
import { useDebouncedValue } from "@/lib/utils/use-debounced-value";
import { useDialogStore } from "@/stores/dialog-store";
import { usePlayerStore } from "@/stores/player-store";
import { SmartPlaylistPanel } from "@/components/smart/smart-playlist-panel";
import { RevisionList } from "@/components/vault/recovery/revision-list";
import { useVaultAccess } from "@/components/vault/recovery/shared";
import { EarlierVersionsLink } from "@/components/timemachine/playlists/earlier-versions-link";
import { useVisualizerFor } from "@/components/visualizer/neighbors/visualizer-for";
import type { RevisionRestoreResult } from "@/lib/vault/revisions";

const PAGE_SIZE = 200;

const SORTS: { value: PlaylistEntrySort; label: string }[] = [
  { value: "position", label: "Custom order" },
  { value: "title", label: "Title" },
  { value: "artist", label: "Artist" },
  { value: "album", label: "Album" },
  { value: "duration", label: "Duration" },
  { value: "added", label: "Date added" },
];

const EXPORTS: { format: ExportFormat; label: string; description: string }[] = [
  { format: "m3u8", label: "M3U8 playlist", description: "For media players" },
  { format: "csv", label: "CSV spreadsheet", description: "Title, artist, album…" },
  { format: "json", label: "JSON", description: "Full details" },
];

type EntriesData = InfiniteData<Paginated<PlaylistEntry>, string | null>;

/** Applies a new order (by id) to the loaded pages, keeping page sizes. */
function reorderPages(data: EntriesData, nextIds: string[]): EntriesData {
  const all = data.pages.flatMap((p) => p.items);
  const byId = new Map(all.map((e) => [e.id, e]));
  const reordered = [...nextIds.map((id) => byId.get(id)).filter((e): e is PlaylistEntry => Boolean(e))];
  let offset = 0;
  return {
    ...data,
    pages: data.pages.map((page) => {
      const items = reordered.slice(offset, offset + page.items.length);
      offset += page.items.length;
      return { ...page, items };
    }),
  };
}

function removeFromPages(data: EntriesData, ids: Set<string>): EntriesData {
  return { ...data, pages: data.pages.map((page) => ({ ...page, items: page.items.filter((e) => !ids.has(e.id)) })) };
}

function PlaylistSkeleton() {
  return (
    <div className="grid gap-6 pt-6" aria-hidden>
      <div className="flex flex-col gap-6 sm:flex-row sm:items-end">
        <Skeleton className="aspect-square w-48 rounded-xl" />
        <div className="grid flex-1 gap-3">
          <Skeleton className="h-4 w-24" />
          <Skeleton className="h-10 w-1/2" />
          <Skeleton className="h-4 w-1/3" />
        </div>
      </div>
      {Array.from({ length: 6 }, (_, i) => (
        <Skeleton key={i} className="h-12" />
      ))}
    </div>
  );
}

export default function PlaylistPage() {
  const { id } = useParams<{ id: string }>();
  const router = useRouter();
  const queryClient = useQueryClient();
  const openDialog = useDialogStore((s) => s.open);
  const { user } = useAuth();
  const [editing, setEditing] = useState(false);
  const [sharing, setSharing] = useState(false);
  const loadAllTracksRef = useRef<(() => Promise<ApiTrack[]>) | null>(null);
  const [covering, setCovering] = useState(false);
  const [merging, setMerging] = useState(false);
  const [downloading, setDownloading] = useState(false);
  const [genre, setGenre] = useState("all");
  const genreId = genre === "all" ? "" : genre;
  const genres = useQuery({ queryKey: queryKeys.genres, queryFn: genresApi.list, staleTime: 5 * 60_000 });
  const [tab, setTab] = useState("tracks");
  const [sort, setSort] = useState<PlaylistEntrySort>("position");
  const [direction, setDirection] = useState<"asc" | "desc">("asc");
  const [filter, setFilter] = useState("");
  const [availableOnly, setAvailableOnly] = useState(false);
  const q = useDebouncedValue(filter.trim(), 300);

  const playlistQuery = useQuery({ queryKey: queryKeys.playlist(id), queryFn: () => playlistsApi.get(id) });
  const entriesKey = queryKeys.playlistEntries(id, sort, direction, q, genreId, availableOnly);
  const entriesQuery = useInfiniteQuery({
    queryKey: entriesKey,
    queryFn: ({ pageParam }) =>
      playlistsApi.entries(id, {
        sort,
        direction,
        q: q || undefined,
        genre_id: genreId || undefined,
        available: availableOnly || undefined,
        limit: PAGE_SIZE,
        cursor: pageParam,
      }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
    enabled: playlistQuery.isSuccess,
  });

  const playlist = playlistQuery.data;
  const viz = useVisualizerFor("playlist", playlist?.id, playlist?.name ?? "");
  const offlineCollection = useOfflineStore((s) => (s.enabled ? (s.collections.find((c) => c.key === `playlist:${id}`) ?? null) : null));
  // Opening a saved playlist brings its offline copy up to date (new tracks saved, removed ones dropped).
  const syncedFor = useRef<number | null>(null);
  useEffect(() => {
    if (!offlineCollection || !playlist || !navigator.onLine || syncedFor.current === playlist.version) return;
    syncedFor.current = playlist.version;
    void loadAllTracksRef.current?.().then((all) => syncCollection("playlist", id, playlist.name, playlist.artwork_url, all)).catch(() => undefined);
  }, [offlineCollection, playlist, id]);
  const entries = useMemo(() => entriesQuery.data?.pages.flatMap((p) => p.items) ?? [], [entriesQuery.data]);
  const positional = sort === "position" && direction === "asc" && !q && !genreId && !availableOnly;
  // Source-managed playlists mirror a subscription; the API refuses edits.
  const managed = playlist?.kind === "source_managed";
  // Phase 42: a Blend keeps this one for its owner and fills it after each refresh; nobody else can open it.
  const kept = playlist?.kind === "blend";
  // Smart playlists take their entries from rules; the API refuses manual adds, removals and reordering.
  const smart = playlist?.kind === "smart";
  // Everything follows the server's `access` for the signed-in user (owner, collaborator, viewer, public).
  const a = playlistAffordances(playlist?.access);
  const canManage = a.canEdit;
  // Sonara Vault: the owner's revisions of the playlist (smart playlists keep theirs as `smart_playlist`).
  const vault = useVaultAccess();
  const showHistory = Boolean(playlist?.is_owner) && vault.use;
  // Download a video link straight into this playlist (no subscription): the server adds the finished download only to
  // the requester's own manual playlists (never a Release Radar snapshot or one a Blend keeps).
  // Phase 43: reported with each play from here.
  const source: PlaySource = { kind: playlist && !playlist.is_owner ? "shared_playlist" : "playlist", ref: id };
  const canDownload = Boolean(playlist?.is_owner) && !managed && !smart && !kept && playlist?.kind !== "snapshot" && hasPermission(user, "acquisition.request");
  const subscriptions = useQuery({
    queryKey: queryKeys.subscriptions,
    queryFn: subscriptionsApi.list,
    enabled: managed && Boolean(playlist?.is_owner) && hasPermission(user, "imports.create"),
  });
  const subscription = subscriptions.data?.items.find((s) => s.playlist_id === id);
  const reorderable = a.canReorder && positional;
  const count = entriesQuery.hasNextPage
    ? (positional || (!q && !genreId && !availableOnly)) && playlist
      ? Math.max(playlist.entry_count, entries.length + 1)
      : entries.length + 1
    : entries.length;

  const { hasNextPage, isFetchingNextPage, fetchNextPage, refetch: refetchEntries } = entriesQuery;
  const needMore = useCallback(() => {
    if (hasNextPage && !isFetchingNextPage) void fetchNextPage();
  }, [hasNextPage, isFetchingNextPage, fetchNextPage]);

  /** Loads every remaining page (for Play / Shuffle on long playlists). */
  const loadAllTracks = useCallback(async (): Promise<ApiTrack[]> => {
    let data = queryClient.getQueryData<EntriesData>(entriesKey);
    // Saved for offline right after opening the page: the first page may not have arrived yet.
    if (!data) {
      await refetchEntries();
      data = queryClient.getQueryData<EntriesData>(entriesKey);
    }
    while (data?.pages.at(-1)?.next_cursor) {
      await fetchNextPage();
      data = queryClient.getQueryData<EntriesData>(entriesKey);
    }
    return (data?.pages.flatMap((p) => p.items) ?? []).map((e) => e.track).filter((t): t is ApiTrack => Boolean(t));
  }, [queryClient, entriesKey, fetchNextPage, refetchEntries]);

  useEffect(() => {
    loadAllTracksRef.current = loadAllTracks;
  }, [loadAllTracks]);

  const afterRestore = (result: RevisionRestoreResult) => {
    invalidatePlaylist(queryClient, id);
    void queryClient.invalidateQueries({ queryKey: queryKeys.playlistActivity(id) });
    if (result.mode === "duplicate" && result.playlist_id) invalidatePlaylist(queryClient, result.playlist_id);
  };

  const handleConflict = (error: unknown, fallback: string) => {
    if (isApiError(error) && error.status === 409) {
      invalidatePlaylist(queryClient, id);
      void queryClient.invalidateQueries({ queryKey: queryKeys.playlistActivity(id) });
      toast.error("Someone else changed this playlist. The latest version is loaded; try again.");
    } else {
      void queryClient.invalidateQueries({ queryKey: queryKeys.playlistEntriesAll(id) });
      toast.error(errorMessage(error, fallback));
    }
  };

  const applyPlaylist = (saved: Playlist) => {
    queryClient.setQueryData(queryKeys.playlist(id), saved);
    void queryClient.invalidateQueries({ queryKey: queryKeys.playlists });
  };

  const move = async (plan: ReorderPlan) => {
    if (!playlist) return;
    queryClient.setQueryData<EntriesData>(entriesKey, (old) => (old ? reorderPages(old, plan.next) : old));
    try {
      applyPlaylist(await playlistsApi.reorder(id, { ...plan.request, expected_version: playlist.version }));
    } catch (error) {
      handleConflict(error, "Couldn’t reorder the playlist.");
    }
  };

  const moveToEnd = async (entryIds: string[]) => {
    if (!playlist || entryIds.length === 0) return;
    const set = new Set(entryIds);
    // Optimistic only when everything is loaded; otherwise the moved rows leave the loaded window.
    queryClient.setQueryData<EntriesData>(entriesKey, (old) => {
      if (!old) return old;
      const ids = old.pages.flatMap((p) => p.items.map((e) => e.id));
      return hasNextPage ? removeFromPages(old, set) : reorderPages(old, [...ids.filter((x) => !set.has(x)), ...ids.filter((x) => set.has(x))]);
    });
    try {
      applyPlaylist(await playlistsApi.reorder(id, { entry_ids: entryIds, expected_version: playlist.version }));
      if (hasNextPage) void queryClient.invalidateQueries({ queryKey: queryKeys.playlistEntriesAll(id) });
    } catch (error) {
      handleConflict(error, "Couldn’t move the tracks.");
    }
  };

  const remove = async (entryIds: string[]) => {
    if (!playlist || entryIds.length === 0) return;
    const set = new Set(entryIds);
    queryClient.setQueryData<EntriesData>(entriesKey, (old) => (old ? removeFromPages(old, set) : old));
    try {
      applyPlaylist(await playlistsApi.removeEntries(id, entryIds, playlist.version));
      toast.success(entryIds.length === 1 ? "Removed from the playlist" : `Removed ${entryIds.length} tracks`);
    } catch (error) {
      handleConflict(error, "Couldn’t remove the tracks.");
    }
  };

  const playFrom = async (index: number) => {
    const loaded = entries;
    const tracks = loaded.map((e) => e.track).filter((t): t is ApiTrack => Boolean(t));
    const target = loaded[index]?.track;
    const start = target ? tracks.indexOf(target) : 0;
    const context = { type: "playlist", id };
    if (!playTracks(tracks, Math.max(0, start), { context, source })) return;
    // Long playlist: append the rest to the queue once loaded, if it's still this playlist playing.
    if (hasNextPage) {
      const all = await loadAllTracks();
      const store = usePlayerStore.getState();
      if (store.context?.type === "playlist" && store.context.id === id) {
        store.addToQueue(all.slice(tracks.length).filter(isPlayable).map(toPlayerTrack), source);
      }
    }
  };

  const duplicate = async () => {
    if (!playlist) return;
    try {
      const copy = await playlistsApi.duplicate(id);
      invalidatePlaylist(queryClient);
      toast.success(`Duplicated as “${copy.name}”`);
      router.push(`/playlists/${copy.id}`);
    } catch (error) {
      toast.error(errorMessage(error, "Couldn’t duplicate the playlist."));
    }
  };

  if (playlistQuery.isPending) return <PlaylistSkeleton />;
  if (playlistQuery.isError || !playlist) {
    const missing = isApiError(playlistQuery.error) && playlistQuery.error.status === 404;
    return (
      <div className="pt-8">
        <ErrorState
          error={playlistQuery.error}
          title={missing ? "This playlist doesn’t exist or isn’t shared with you" : "Couldn’t load this playlist"}
          onRetry={missing ? undefined : () => void playlistQuery.refetch()}
        />
      </div>
    );
  }

  const allTracks = entries.map((e) => e.track).filter((t): t is ApiTrack => Boolean(t));
  const VisibilityIcon = playlist.visibility === "private" ? Lock : playlist.visibility === "shared" ? Users : Globe;
  const badges = playlistBadges(playlist);
  const offlineSaved = offlineCollection !== null;
  const showAddedBy = playlist.member_count > 0 || playlist.collaborative;

  const page = (
    <div className="grid min-w-0 gap-6 pt-6">
      <header className="grid gap-6" {...headerArt(playlist.artwork_url ?? playlist.cover_urls[0])}>
        <div className="flex min-w-0 flex-col gap-6 sm:flex-row sm:items-end">
          <PlaylistCover playlist={playlist} size={512} className="aspect-square w-48 shadow-2xl sm:w-56" />
          <div className="grid min-w-0 gap-2">
            <p className="flex items-center gap-1.5 text-xs font-semibold uppercase tracking-[0.1em] text-muted-foreground">
              <VisibilityIcon className="size-3.5" aria-hidden />
              {smart ? "Smart playlist" : "Playlist"}
              {playlist.visibility === "private" ? " · private" : playlist.visibility === "shared" ? " · shared with selected people" : " · visible to everyone"}
            </p>
            <h1 className="break-words text-3xl font-semibold tracking-[-0.03em] text-balance md:text-5xl" data-testid="playlist-title">
              {playlist.name}
            </h1>
            {(badges.length > 0 || offlineSaved) && (
              <div className="flex flex-wrap gap-1.5" data-testid="playlist-badges">
                <OfflineBadge kind="playlist" id={id} />
                {badges.map((b) => (
                  <Badge key={b} variant={b === "Collaborative" ? "default" : "secondary"}>
                    {b}
                  </Badge>
                ))}
              </div>
            )}
            {playlist.description && <p className="max-w-2xl whitespace-pre-line text-sm text-muted-foreground">{playlist.description}</p>}
            <p className="text-sm text-muted-foreground">
              <span className="font-medium text-foreground">{personName(playlist.owner)}</span>
              {" · "}
              {playlist.entry_count} track{playlist.entry_count === 1 ? "" : "s"}
              {playlist.duration_ms > 0 && `, ${formatLongDuration(playlist.duration_ms)}`}
            </p>
          </div>
        </div>
        <OfflineToggle kind="playlist" id={id} name={playlist.name} artworkUrl={playlist.artwork_url ?? playlist.cover_urls[0] ?? null} loadTracks={loadAllTracks} />
        <CollectionActions
          tracks={allTracks}
          context={{ type: "playlist", id }}
          label={playlist.name}
          addPayload={{ playlist_id: id }}
          moduleTarget={{ type: "playlist", id }}
          disabled={entriesQuery.isPending}
          onPlay={(shuffle) => {
            void loadAllTracks().then((all) => playTracks(all, 0, { context: { type: "playlist", id }, shuffle, source }));
          }}
          extraButtons={
            <>
              {canDownload && (
                <Button variant="outline" size="lg" className="h-11 rounded-full" onClick={() => setDownloading(true)} data-testid="playlist-add-from-link">
                  <Link2 aria-hidden /> Add from link
                </Button>
              )}
              {a.canShare ? (
                <Button variant="outline" size="lg" className="h-11 rounded-full" onClick={() => setSharing(true)} data-testid="playlist-share">
                  <Share2 aria-hidden /> Share
                </Button>
              ) : !playlist.is_owner ? (
                <Button variant="outline" size="lg" className="h-11 rounded-full" onClick={() => void duplicate()}>
                  <Copy aria-hidden /> Duplicate
                </Button>
              ) : null}
            </>
          }
          extraMenu={(kit: MenuKit) => (
            <>
              {canManage && (
                <kit.Item onSelect={() => setEditing(true)}>
                  <Pencil aria-hidden /> Edit details
                </kit.Item>
              )}
              {canManage && (
                <kit.Item onSelect={() => setCovering(true)}>
                  <ImageUp aria-hidden /> Change cover…
                </kit.Item>
              )}
              {a.canAdd && (
                <kit.Item onSelect={() => setMerging(true)}>
                  <Merge aria-hidden /> Merge playlists into this…
                </kit.Item>
              )}
              {a.canShare && (
                <kit.Item onSelect={() => setSharing(true)}>
                  <Share2 aria-hidden /> Share…
                </kit.Item>
              )}
              <kit.Item onSelect={() => void duplicate()}>
                <Copy aria-hidden /> Duplicate
              </kit.Item>
              {viz.menuItem(kit)}
              {a.canLeave && (
                <kit.Item onSelect={() => setTab("people")}>
                  <LogOut aria-hidden /> Leave playlist…
                </kit.Item>
              )}
              {canManage && (
                <kit.Item variant="destructive" onSelect={() => openDialog({ kind: "delete-playlist", id, name: playlist.name, navigateAway: true })}>
                  <Trash2 aria-hidden /> Delete
                </kit.Item>
              )}
            </>
          )}
        />
      </header>
      <ModuleSlot slot="playlist.header" context={{ playlist_id: playlist.id }} />

      {smart && <SmartPlaylistPanel id={id} isOwner={playlist.is_owner} />}
      {managed && (
        <div className="flex flex-wrap items-center gap-3 rounded-xl border bg-card p-3 text-sm" data-testid="source-managed-banner">
          <Rss className="size-4 shrink-0 text-brand-text" aria-hidden />
          <p className="min-w-0 flex-1 text-muted-foreground">
            <span className="font-medium text-foreground">Synchronized from a subscription.</span> This playlist mirrors its source and
            can’t be edited directly. Duplicate it for an editable copy.
          </p>
          {subscription && (
            <Button asChild size="sm" variant="outline">
              <Link href={`/subscriptions/${subscription.id}`}>Manage subscription</Link>
            </Button>
          )}
        </div>
      )}
      {kept && (
        <div className="flex flex-wrap items-center gap-3 rounded-xl border bg-card p-3 text-sm" data-testid="kept-by-blend-banner">
          <Blend className="size-4 shrink-0 text-brand-text" aria-hidden />
          <p className="min-w-0 flex-1 text-muted-foreground">
            <span className="font-medium text-foreground">Kept by a Blend.</span> The Blend puts its playlist here after each refresh, so it can’t be edited directly. Duplicate it for
            an editable copy. If you delete it, the Blend stops keeping one.
          </p>
        </div>
      )}
      <Tabs value={tab} onValueChange={setTab} className="min-w-0 gap-4">
        <TabsList aria-label="Playlist sections">
          <TabsTrigger value="tracks">Tracks</TabsTrigger>
          <TabsTrigger value="activity">Activity</TabsTrigger>
          {showHistory && <TabsTrigger value="history">History</TabsTrigger>}
          {a.canSeeMembers && <TabsTrigger value="people">People{playlist.member_count > 0 ? ` (${playlist.member_count + 1})` : ""}</TabsTrigger>}
        </TabsList>
        <TabsContent value="activity" className="min-w-0">
          <PlaylistActivityPanel playlistId={id} />
        </TabsContent>
        {showHistory && (
          <TabsContent value="history" className="grid min-w-0 gap-3" data-testid="playlist-history">
            <p className="text-sm text-muted-foreground text-pretty">
              Sonara keeps the playlist as it was before each change. Compare a revision with now, put back tracks that went missing, or make a copy from it. The playlist as it is
              now is kept as a revision first, so you can undo a restore.
            </p>
            <EarlierVersionsLink playlistId={id} />
            <RevisionList
              entityType={smart ? "smart_playlist" : "playlist"}
              entityId={id}
              emptyText="Earlier states of this playlist appear here after it changes."
              onRestored={afterRestore}
            />
          </TabsContent>
        )}
        {a.canSeeMembers && (
          <TabsContent value="people" className="min-w-0">
            <PlaylistMembersPanel playlist={playlist} onManage={a.canShare ? () => setSharing(true) : undefined} />
          </TabsContent>
        )}
        <TabsContent value="tracks" className="grid min-w-0 gap-6">
      <div className="flex flex-wrap items-center gap-2">
        <div className="relative min-w-0 flex-1 basis-56 sm:max-w-xs">
          <Search className="pointer-events-none absolute left-2.5 top-1/2 size-4 -translate-y-1/2 text-muted-foreground" aria-hidden />
          <Input type="search" aria-label="Filter this playlist" placeholder="Filter tracks" value={filter} onChange={(e) => setFilter(e.target.value)} className="pl-8" />
        </div>
        <SelectField
          aria-label="Filter by genre"
          className="w-44"
          value={genre}
          onValueChange={setGenre}
          options={[
            { value: "all", label: "All genres" },
            ...[...(genres.data?.items ?? [])].filter((g) => g.track_count > 0).sort((x, y) => x.name.localeCompare(y.name)).map((g) => ({ value: g.id, label: g.name })),
          ]}
        />
        <div className="flex items-center gap-2">
          <Switch id="playlist-available-only" checked={availableOnly} onCheckedChange={setAvailableOnly} />
          <Label htmlFor="playlist-available-only" className="text-sm font-normal text-muted-foreground">
            Hide unavailable
          </Label>
        </div>
        {(filter || genreId || availableOnly) && (
          <Button
            variant="ghost"
            className="h-9"
            onClick={() => {
              setFilter("");
              setGenre("all");
              setAvailableOnly(false);
            }}
          >
            Clear filters
          </Button>
        )}
        <SelectField aria-label="Sort by" className="w-40" value={sort} onValueChange={setSort} options={SORTS} />
        <Button
          variant="outline"
          size="icon"
          className="size-9"
          aria-label={direction === "asc" ? "Ascending order (switch to descending)" : "Descending order (switch to ascending)"}
          onClick={() => setDirection((d) => (d === "asc" ? "desc" : "asc"))}
        >
          {direction === "asc" ? <ArrowUpNarrowWide aria-hidden /> : <ArrowDownWideNarrow aria-hidden />}
        </Button>
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <Button variant="outline" className="h-9">
              <Download aria-hidden /> Export
            </Button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end" className="w-56">
            <DropdownMenuLabel className="text-xs font-normal text-muted-foreground">Download as</DropdownMenuLabel>
            {EXPORTS.map((e) => (
              <DropdownMenuItem key={e.format} asChild>
                <a href={playlistsApi.exportUrl(id, e.format)} download data-testid={`export-${e.format}`}>
                  <span className="grid">
                    <span>{e.label}</span>
                    <span className="text-xs text-muted-foreground">{e.description}</span>
                  </span>
                </a>
              </DropdownMenuItem>
            ))}
          </DropdownMenuContent>
        </DropdownMenu>
      </div>
      {a.canReorder && !positional && entries.length > 1 && (
        <p className="-mt-3 text-xs text-muted-foreground">Switch to custom order with no filter to reorder by dragging.</p>
      )}

      {entriesQuery.isPending ? (
        <div className="grid gap-2" aria-hidden>
          {Array.from({ length: 6 }, (_, i) => (
            <Skeleton key={i} className="h-12" />
          ))}
        </div>
      ) : entriesQuery.isError ? (
        <ErrorState error={entriesQuery.error} title="Couldn’t load the tracks" onRetry={() => void entriesQuery.refetch()} />
      ) : entries.length === 0 ? (
        q || genreId ? (
          <EmptyState icon={Search} title={q ? `No tracks match “${q}”` : "No tracks in this genre"} />
        ) : (
          <EmptyState
            icon={ListMusic}
            title="This playlist is empty"
            description={
              managed
                ? "Tracks appear here after the subscription’s next successful sync."
                : smart
                  ? "No tracks match the rules right now. Edit the rules, or wait for music that matches."
                  : a.canAdd
                  ? canDownload
                    ? "Use “Add to playlist” on any track, album or artist, or download a video link straight into it."
                    : "Use “Add to playlist” on any track, album or artist."
                  : "Nothing has been added yet."
            }
            action={
              a.canAdd ? (
                <div className="flex flex-wrap justify-center gap-2">
                  <Button asChild variant="outline">
                    <Link href="/search">Find music</Link>
                  </Button>
                  {canDownload && (
                    <Button variant="outline" onClick={() => setDownloading(true)}>
                      <Link2 aria-hidden /> Add from link
                    </Button>
                  )}
                </div>
              ) : undefined
            }
          />
        )
      ) : (
        <PlaylistEntryList
          entries={entries}
          count={count}
          onNeedMore={needMore}
          affordances={a}
          meId={user?.id ?? null}
          showAddedBy={showAddedBy}
          reorderable={reorderable}
          onPlay={(index) => void playFrom(index)}
          onMove={(plan) => void move(plan)}
          onRemove={(ids) => void remove(ids)}
          onMoveToEnd={(ids) => void moveToEnd(ids)}
        />
      )}

        </TabsContent>
      </Tabs>
      <ModuleSlot slot="playlist.footer" context={{ playlist_id: playlist.id }} />

      {canManage && <EditPlaylistDialog playlist={playlist} open={editing} onOpenChange={setEditing} />}
      {a.canShare && <ShareDialog playlist={playlist} open={sharing} onOpenChange={setSharing} />}
      {canManage && <CoverDialog playlist={playlist} open={covering} onOpenChange={setCovering} />}
      {a.canAdd && <MergeDialog playlist={playlist} open={merging} onOpenChange={setMerging} />}
      {viz.dialog}
      {canDownload && <AddDownloadDialog open={downloading} onOpenChange={setDownloading} playlistId={playlist.id} />}
    </div>
  );
  return <PlaySourceScope source={source}>{page}</PlaySourceScope>;
}
