"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ExternalLink, FileDown, Folder, ListMusic, RefreshCw, Rss, X } from "lucide-react";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { toast } from "sonner";
import { FolderPicker } from "@/components/playlists/folder-picker";
import { NewSubscriptionDialog, type SubscriptionSource } from "@/components/subscriptions/new-subscription-dialog";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { FormField } from "@/components/ui/form-field";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { importsApi, spotifyApi } from "@/lib/api/endpoints";
import { queryKeys } from "@/lib/api/query-keys";
import type { PlaylistFolder, SpotifyPlaylist } from "@/lib/api/types";
import { listedPlaylists } from "@/lib/integrations/in-sonara";
import { MONITOR_RESTRICTION, playlistOwnerLabel, spotifyErrorMessage } from "@/lib/integrations/spotify";
import { usePlaylistsIndex } from "@/lib/library/use-playlists";
import { NO_FOLDER, folderFields, folderLabel, targetFor, type FolderChoice, type FolderTarget } from "@/lib/playlists/folders";
import { cn } from "@/lib/utils";
import { InSonaraNote, ShowImportedSwitch } from "./in-sonara";

const RESTRICTION_ID = "spotify-playlist-restriction";

function PlaylistRow({
  playlist,
  folder,
  folders,
  selected,
  onSelect,
  importing,
  busy,
  onImport,
  onMonitor,
}: {
  playlist: SpotifyPlaylist;
  folder: FolderTarget;
  folders: PlaylistFolder[];
  selected: boolean;
  onSelect: (selected: boolean) => void;
  importing: boolean;
  busy: boolean;
  onImport: () => void;
  onMonitor: () => void;
}) {
  const blocked = !playlist.can_monitor;
  const known = playlist.in_sonara ?? null;
  const monitored = known?.status === "monitored";
  const meta = [
    playlistOwnerLabel(playlist),
    playlist.track_count === null ? null : `${playlist.track_count.toLocaleString()} track${playlist.track_count === 1 ? "" : "s"}`,
  ]
    .filter(Boolean)
    .join(" · ");
  const folderName = blocked ? null : folderLabel(folder, folders);
  return (
    <li
      className={cn(
        "flex flex-wrap items-center gap-x-3 gap-y-2 rounded-xl border bg-background/40 px-3 py-2.5",
        blocked && "bg-muted/30",
        selected && "border-brand/60 bg-brand/5",
      )}
      data-testid="spotify-playlist"
      data-restricted={blocked || undefined}
    >
      <Checkbox
        checked={selected}
        onCheckedChange={(v) => onSelect(v === true)}
        disabled={blocked}
        aria-label={`Select “${playlist.name}”`}
        aria-describedby={blocked ? RESTRICTION_ID : undefined}
      />
      {/* Cover art is not shown: the gateway's CSP only allows images from Sonara itself. */}
      <span className={cn("grid size-10 shrink-0 place-items-center rounded-lg bg-muted text-muted-foreground", blocked && "opacity-60")} aria-hidden>
        <ListMusic className="size-5" />
      </span>
      <div className={cn("grid min-w-0 flex-1 basis-40 gap-0.5", blocked && "opacity-60")}>
        <span className="flex min-w-0 items-center gap-1.5">
          <span className="truncate text-sm font-medium" title={playlist.name}>
            {playlist.name}
          </span>
          <a
            href={playlist.url}
            target="_blank"
            rel="noopener noreferrer"
            className="shrink-0 rounded-sm text-muted-foreground outline-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring"
            aria-label={`Open “${playlist.name}” on Spotify`}
          >
            <ExternalLink className="size-3.5" aria-hidden />
          </a>
        </span>
        <span className="truncate text-xs text-muted-foreground">
          {meta}
          {blocked && " · followed, can’t be read"}
        </span>
        {known && <InSonaraNote value={known} />}
        {folderName && (
          <span className="flex min-w-0 items-center gap-1 text-xs text-muted-foreground" data-testid="spotify-playlist-folder">
            <Folder className="size-3.5 shrink-0" aria-hidden />
            <span className="truncate">
              Goes into {folderName}
              {folder.kind === "new" && " (new folder)"}
            </span>
          </span>
        )}
      </div>
      <div className="flex shrink-0 gap-2">
        <Button
          type="button"
          size="sm"
          variant="outline"
          disabled={blocked || busy}
          aria-describedby={blocked ? RESTRICTION_ID : undefined}
          onClick={onImport}
        >
          <FileDown aria-hidden /> {importing ? "Importing…" : known && !monitored ? "Import again" : "Import"}
        </Button>
        {/* A playlist is monitored once: its note links to the subscription's playlist. */}
        <Button type="button" size="sm" variant="outline" disabled={blocked || busy || monitored} aria-describedby={blocked ? RESTRICTION_ID : undefined} onClick={onMonitor}>
          <Rss aria-hidden /> Monitor
        </Button>
      </div>
    </li>
  );
}

/** The signed-in user's Spotify playlists, with one-time import and monitoring, one at a time or several at once. */
export function SpotifyPlaylists() {
  const router = useRouter();
  const queryClient = useQueryClient();
  const folders = usePlaylistsIndex().data?.folders ?? [];
  const [choice, setChoice] = useState<FolderChoice>(NO_FOLDER);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  // Playlists already imported or monitored are hidden on every visit until shown (not remembered: the list is for
  // what's left to bring in).
  const [showImported, setShowImported] = useState(false);
  const [monitor, setMonitor] = useState<SubscriptionSource[] | null>(null);
  const [progress, setProgress] = useState(0);
  const playlists = useQuery({
    queryKey: queryKeys.spotifyPlaylists,
    queryFn: async () => {
      try {
        return await spotifyApi.playlists();
      } catch (error) {
        // A revoked or expired connection flips the account to "error"; refresh the status card.
        void queryClient.invalidateQueries({ queryKey: queryKeys.spotifyStatus });
        throw error;
      }
    },
    retry: false,
  });
  const target = (playlist: SpotifyPlaylist) => targetFor(choice, playlist.name, folders);
  const folderReady = () => {
    if (choice.kind === "new" && !choice.name.trim()) {
      toast.error("Name the new folder first, or choose another.");
      return false;
    }
    return true;
  };
  const importPlaylist = useMutation({
    mutationFn: (playlist: SpotifyPlaylist) => importsApi.spotify({ url: playlist.url, ...folderFields(target(playlist)) }),
    onSuccess: (created) => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.imports });
      void queryClient.invalidateQueries({ queryKey: queryKeys.spotifyPlaylists });
      toast.success(`Importing “${created.name}”`);
      router.push(`/imports/${created.id}`);
    },
    onError: (error) => toast.error(spotifyErrorMessage(error, "Couldn’t import that playlist.")),
  });
  // Several at once, one after another; each import's page then creates its playlist in the chosen folder.
  const importMany = useMutation({
    mutationFn: async (list: SpotifyPlaylist[]) => {
      const failed: string[] = [];
      for (const [i, playlist] of list.entries()) {
        setProgress(i + 1);
        try {
          await importsApi.spotify({ url: playlist.url, ...folderFields(target(playlist)) });
        } catch (error) {
          failed.push(`${playlist.name}: ${spotifyErrorMessage(error, "couldn’t import")}`);
        }
      }
      return { started: list.length - failed.length, failed };
    },
    onSuccess: ({ started, failed }) => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.imports });
      void queryClient.invalidateQueries({ queryKey: queryKeys.spotifyPlaylists });
      setSelected(new Set());
      if (failed.length) toast.error(`Couldn’t import ${failed.length}: ${failed.join(" · ")}`);
      if (started) {
        toast.success(`Importing ${started} playlist${started === 1 ? "" : "s"}`);
        router.push("/imports");
      }
    },
  });
  const busy = importPlaylist.isPending || importMany.isPending;

  if (playlists.isPending) return <ListSkeleton rows={4} />;
  if (playlists.isError) {
    return (
      <ErrorState
        error={new Error(spotifyErrorMessage(playlists.error, "Spotify didn’t return your playlists."))}
        title="Couldn’t load your Spotify playlists"
        onRetry={() => void playlists.refetch()}
      />
    );
  }

  const items = [...playlists.data.items].sort((a, b) => Number(b.can_monitor) - Number(a.can_monitor));
  const { shown, imported } = listedPlaylists(items, showImported);
  // Selection, "select all", bulk actions and folder hints cover only the playlists shown.
  const readable = shown.filter((p) => p.can_monitor);
  const blocked = shown.length - readable.length;
  const chosen = readable.filter((p) => selected.has(p.id));
  const toggleImported = (on: boolean) => {
    setShowImported(on);
    if (!on) setSelected((current) => new Set([...current].filter((id) => !items.some((p) => p.id === id && p.in_sonara))));
  };
  const toggle = (id: string, on: boolean) =>
    setSelected((current) => {
      const next = new Set(current);
      if (on) next.add(id);
      else next.delete(id);
      return next;
    });
  const sorted = choice.kind === "auto" ? readable.filter((p) => target(p).kind !== "none") : [];
  const autoFolders = new Set(sorted.map((p) => folderLabel(target(p), folders)?.toLocaleLowerCase()));
  const monitorPlaylists = (list: SpotifyPlaylist[]) => {
    if (folderReady()) setMonitor(list.map((p) => ({ url: p.url, name: p.name, folder: target(p) })));
  };

  if (items.length === 0) {
    return <EmptyState icon={ListMusic} title="No playlists on this Spotify account" description="Playlists you create or follow on Spotify appear here." />;
  }

  return (
    <div className="grid min-w-0 gap-3" data-testid="spotify-playlists">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-sm text-muted-foreground">
          {items.length.toLocaleString()} playlist{items.length === 1 ? "" : "s"} · {items.filter((p) => p.can_monitor).length.toLocaleString()} can be imported or monitored
        </p>
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
          {imported > 0 && <ShowImportedSwitch count={imported} checked={showImported} onCheckedChange={toggleImported} />}
          <Button type="button" size="sm" variant="ghost" onClick={() => void playlists.refetch()} disabled={playlists.isFetching}>
            <RefreshCw className={cn(playlists.isFetching && "animate-spin")} aria-hidden /> Refresh
          </Button>
        </div>
      </div>
      <FormField
        label="Put new playlists in"
        hint={
          choice.kind === "auto"
            ? sorted.length > 0
              ? `${sorted.length.toLocaleString()} playlist${sorted.length === 1 ? "" : "s"} named after a month go into ${autoFolders.size.toLocaleString()} folder${autoFolders.size === 1 ? "" : "s"}; the rest go to the top level. A folder that doesn’t exist yet is made with its first playlist.`
              : "None of these playlist names has a month and a year, so they go to the top level."
            : "Applies to Import and Monitor below. A new folder is made with the first playlist that goes in it."
        }
        className="max-w-xl"
      >
        {(control) => <FolderPicker {...control} value={choice} onChange={setChoice} folders={folders} allowAuto />}
      </FormField>
      {blocked > 0 && (
        <p id={RESTRICTION_ID} className="rounded-lg border bg-background/40 px-3 py-2 text-xs text-muted-foreground">
          {MONITOR_RESTRICTION}
        </p>
      )}
      {readable.length > 0 && (
        <div className="flex min-h-9 flex-wrap items-center gap-x-3 gap-y-2 px-3" data-testid="spotify-selection">
          <Checkbox
            checked={chosen.length === 0 ? false : chosen.length === readable.length ? true : "indeterminate"}
            onCheckedChange={(v) => setSelected(v === true ? new Set(readable.map((p) => p.id)) : new Set())}
            aria-label="Select every playlist that can be imported"
          />
          <span className="text-sm text-muted-foreground" aria-live="polite">
            {chosen.length > 0 ? `${chosen.length.toLocaleString()} selected` : "Select playlists to import or monitor several at once"}
          </span>
          {chosen.length > 0 && (
            <div className="ml-auto flex flex-wrap gap-2">
              <Button type="button" size="sm" disabled={busy} onClick={() => folderReady() && importMany.mutate(chosen)}>
                <FileDown aria-hidden /> {importMany.isPending ? `Importing ${progress} of ${chosen.length}…` : `Import ${chosen.length}`}
              </Button>
              <Button type="button" size="sm" variant="outline" disabled={busy} onClick={() => monitorPlaylists(chosen)}>
                <Rss aria-hidden /> Monitor {chosen.length}
              </Button>
              <Button type="button" size="sm" variant="ghost" disabled={busy} onClick={() => setSelected(new Set())}>
                <X aria-hidden /> Clear
              </Button>
            </div>
          )}
        </div>
      )}
      {shown.length === 0 && (
        <p className="rounded-xl border border-dashed px-3 py-6 text-center text-sm text-muted-foreground" data-testid="spotify-all-imported">
          Every playlist on this account is already imported or monitored.
        </p>
      )}
      <ul className="grid gap-2">
        {shown.map((playlist) => (
          <PlaylistRow
            key={playlist.id}
            playlist={playlist}
            folder={target(playlist)}
            folders={folders}
            selected={selected.has(playlist.id)}
            onSelect={(on) => toggle(playlist.id, on)}
            importing={importPlaylist.isPending && importPlaylist.variables?.id === playlist.id}
            busy={busy}
            onImport={() => folderReady() && importPlaylist.mutate(playlist)}
            onMonitor={() => monitorPlaylists([playlist])}
          />
        ))}
      </ul>
      <NewSubscriptionDialog
        open={monitor !== null}
        onOpenChange={(open) => !open && setMonitor(null)}
        initialUrl={monitor?.[0]?.url}
        initialName={monitor?.length === 1 ? monitor[0].name : undefined}
        initialFolder={monitor?.length === 1 ? monitor[0].folder : undefined}
        sources={monitor ?? undefined}
      />
    </div>
  );
}
