"use client";

import { useMutation, useQuery } from "@tanstack/react-query";
import { CloudOff, Download, HardDriveDownload, Play, Trash2, WifiOff } from "lucide-react";
import { useEffect, useState } from "react";
import { toast } from "sonner";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Switch } from "@/components/ui/switch";
import { albumsApi, favoritesApi, playlistsApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import type { ApiTrack } from "@/lib/api/types";
import { useAuth, useMeQuery } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { useDemoRestriction } from "@/lib/auth/use-demo";
import { DemoReason } from "@/components/demo/demo-reason";
import { formatStorage } from "@/lib/admin/admin";
import { OFFLINE_QUALITIES, collectionBytes, collectionKey, savedCount, totalBytes, type OfflineCollection, type OfflineKind, type OfflineQuality } from "@/lib/offline/bookkeeping";
import {
  StorageFullError,
  claimOffline,
  loadOffline,
  offlineSupport,
  readOfflineQuality,
  removeAllOffline,
  removeCollection,
  requestPersist,
  saveCollection,
  storageEstimate,
  writeOfflineQuality,
} from "@/lib/offline/offline";
import { toPlayerTrack } from "@/lib/library/track-mapping";
import { usePlayerStore } from "@/stores/player-store";
import { usePlaybackSettings } from "@/stores/playback-settings-store";
import { useOfflineStore } from "@/stores/offline-store";
import { useDeviceWords } from "@/lib/desktop/use-device-words";
import { StreamCacheManager } from "./stream-cache";

/** Reloads the offline records into the store. */
export async function refreshOffline(): Promise<void> {
  if (!useOfflineStore.getState().supported) return;
  try {
    const { collections, tracks } = await loadOffline();
    useOfflineStore.getState().set({ collections, sizes: new Map([...tracks].map(([id, t]) => [id, t.size])) });
  } catch {
    // IndexedDB unavailable (private mode in some browsers): nothing saved.
  }
}

async function fetchAllPlaylistTracks(id: string): Promise<ApiTrack[]> {
  const out: ApiTrack[] = [];
  let cursor: string | null = null;
  do {
    const page: { items: { track: ApiTrack | null }[]; next_cursor: string | null } = await playlistsApi.entries(id, { limit: 200, cursor: cursor ?? undefined });
    out.push(...page.items.map((e) => e.track).filter((t): t is ApiTrack => Boolean(t)));
    cursor = page.next_cursor;
  } while (cursor);
  return out;
}

async function fetchAllLiked(): Promise<ApiTrack[]> {
  const out: ApiTrack[] = [];
  let cursor: string | null = null;
  do {
    const page: { items: { track: ApiTrack }[]; next_cursor: string | null } = await favoritesApi.tracks({ limit: 200, cursor: cursor ?? undefined });
    out.push(...page.items.map((i) => i.track));
    cursor = page.next_cursor;
  } while (cursor);
  return out;
}

/** The current tracks of a saved collection, from the server. */
async function currentTracks(c: OfflineCollection): Promise<ApiTrack[]> {
  if (c.kind === "playlist" && c.id) return fetchAllPlaylistTracks(c.id);
  if (c.kind === "album" && c.id) return (await albumsApi.get(c.id)).tracks;
  return fetchAllLiked();
}

const running = new Set<string>();

/** Saves or re-syncs one collection, with progress in the store. */
export async function syncCollection(kind: OfflineKind, id: string | null, name: string, artworkUrl: string | null, tracks: ApiTrack[]): Promise<{ saved: number; failed: number } | null> {
  const key = collectionKey(kind, id);
  if (running.has(key)) return null;
  running.add(key);
  const store = useOfflineStore.getState();
  try {
    const result = await saveCollection(
      { kind, id, name, artworkUrl, tracks: tracks.map(toPlayerTrack) },
      {
        quality: readOfflineQuality(),
        formats: usePlaybackSettings.getState().formats,
        onProgress: (done, total) => useOfflineStore.getState().set({ progress: { ...useOfflineStore.getState().progress, [key]: { done, total } } }),
      },
    );
    return result;
  } finally {
    running.delete(key);
    const { [key]: _done, ...rest } = useOfflineStore.getState().progress;
    void _done;
    store.set({ progress: rest });
    await refreshOffline();
  }
}

/**
 * Runs for signed-in listeners: works out whether offline listening is available, tracks the network
 * state, and re-syncs saved collections when the connection comes back.
 */
export function OfflineManager() {
  const { user } = useAuth();
  const me = useMeQuery();
  const enabled = Boolean(me.data?.features?.offline_downloads) && hasPermission(user, "library.stream");
  useEffect(() => {
    const support = offlineSupport();
    useOfflineStore.getState().set({ enabled, supported: support.supported, unsupportedReason: support.reason });
    if (support.supported && user) {
      void claimOffline({ id: user.id, username: user.username, display_name: user.display_name }).then(refreshOffline);
    }
  }, [enabled, user]);
  useEffect(() => {
    const sync = async () => {
      if (!useOfflineStore.getState().supported || !useOfflineStore.getState().enabled) return;
      for (const c of useOfflineStore.getState().collections) {
        try {
          await syncCollection(c.kind, c.id, c.name, c.artworkUrl, await currentTracks(c));
        } catch {
          // Removed or no longer shared: keep what's saved until the listener removes it.
        }
      }
    };
    const on = () => {
      useOfflineStore.getState().set({ online: true });
      void sync();
    };
    const off = () => useOfflineStore.getState().set({ online: false });
    window.addEventListener("online", on);
    window.addEventListener("offline", off);
    useOfflineStore.getState().set({ online: navigator.onLine });
    return () => {
      window.removeEventListener("online", on);
      window.removeEventListener("offline", off);
    };
  }, []);
  // Phase 34: the streaming cache's settings and protected tracks, told to the service worker.
  return <StreamCacheManager />;
}

/** "Available offline" on an album or playlist (and Liked Songs). */
export function OfflineToggle({ kind, id, name, artworkUrl, loadTracks }: { kind: OfflineKind; id: string | null; name: string; artworkUrl: string | null; loadTracks: () => Promise<ApiTrack[]> }) {
  const { enabled, supported, unsupportedReason, online } = useOfflineStore();
  const key = collectionKey(kind, id);
  const collection = useOfflineStore((s) => s.collections.find((c) => c.key === key) ?? null);
  const sizes = useOfflineStore((s) => s.sizes);
  const progress = useOfflineStore((s) => s.progress[key]);
  const [busy, setBusy] = useState(false);
  const words = useDeviceWords();
  const demo = useDemoRestriction("file_downloads");
  if (!enabled && demo)
    // Demo guests see the control, switched off, with the reason.
    return (
      <div className="flex min-w-0 items-center gap-2 rounded-full border px-3 py-1.5" data-testid="offline-toggle">
        <HardDriveDownload className="size-4 shrink-0 text-muted-foreground" aria-hidden />
        <label htmlFor={`offline-${key}`} className="grid min-w-0">
          <span className="text-sm font-medium">Available offline</span>
          <DemoReason id={`offline-${key}-demo`} />
        </label>
        <Switch id={`offline-${key}`} checked={false} disabled aria-describedby={`offline-${key}-demo`} aria-label={`Keep “${name}” available offline`} />
      </div>
    );
  if (!enabled) return null;
  const saved = Boolean(collection);
  const stored = new Set(sizes.keys());
  const status = progress
    ? `Saving ${progress.done} of ${progress.total}…`
    : collection
      ? `${savedCount(collection, stored)} of ${collection.trackIds.length} tracks · ${formatStorage(collectionBytes(collection, new Map([...sizes].map(([k, v]) => [k, { size: v }]))))}`
      : supported
        ? "Save to this device"
        : (unsupportedReason ?? `Not available in ${words.software}`);
  const toggle = async (on: boolean) => {
    setBusy(true);
    try {
      if (on) {
        void requestPersist();
        const all = await loadTracks();
        // Phase 20: parts of a compilation play a span of another file; they can't be kept offline yet.
        const parts = all.filter((t) => t.segment).length;
        const tracks = all.filter((t) => !t.segment);
        if (parts > 0 && tracks.length === 0) {
          toast.info("Parts of a compilation can’t be saved offline yet.");
          return;
        }
        const result = await syncCollection(kind, id, name, artworkUrl, tracks);
        if (parts > 0) toast.info(`${parts} part${parts === 1 ? "" : "s"} of a compilation can’t be saved offline yet and ${parts === 1 ? "was" : "were"} left out.`);
        if (result && result.failed > 0) toast.info(`${result.failed} track${result.failed === 1 ? "" : "s"} couldn’t be saved and ${result.failed === 1 ? "was" : "were"} skipped.`);
        else if (result) toast.success(`“${name}” is available offline`);
      } else {
        await removeCollection(key);
        await refreshOffline();
        toast.success(`Removed the offline copy of “${name}”`);
      }
    } catch (error) {
      toast.error(error instanceof StorageFullError ? error.message : errorMessage(error, "Couldn’t save for offline listening."));
      await refreshOffline();
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="flex min-w-0 items-center gap-2 rounded-full border px-3 py-1.5" data-testid="offline-toggle" data-saved={saved || undefined}>
      <HardDriveDownload className="size-4 shrink-0 text-muted-foreground" aria-hidden />
      <label htmlFor={`offline-${key}`} className="grid min-w-0 cursor-pointer">
        <span className="text-sm font-medium">Available offline</span>
        <span className="truncate text-xs text-muted-foreground" aria-live="polite" data-testid="offline-status">
          {status}
        </span>
      </label>
      <Switch
        id={`offline-${key}`}
        checked={saved}
        disabled={!supported || busy || Boolean(progress) || (!online && !saved)}
        onCheckedChange={(on) => void toggle(on)}
        aria-label={`Keep “${name}” available offline`}
      />
    </div>
  );
}

/** A small "Offline" badge for saved items. */
export function OfflineBadge({ kind, id }: { kind: OfflineKind; id: string | null }) {
  const saved = useOfflineStore((s) => s.enabled && s.collections.some((c) => c.key === collectionKey(kind, id)));
  if (!saved) return null;
  return (
    <Badge variant="secondary" className="gap-1" data-testid="offline-badge">
      <Download className="size-3" aria-hidden /> Offline
    </Badge>
  );
}

function OfflineMusicList({ onPlay }: { onPlay?: () => void }) {
  const collections = useOfflineStore((s) => s.collections);
  const sizes = useOfflineStore((s) => s.sizes);
  const play = async (c: OfflineCollection) => {
    const { tracks } = await loadOffline();
    const list = c.trackIds.map((id) => tracks.get(id)?.track).filter((t): t is NonNullable<typeof t> => Boolean(t));
    if (list.length === 0) {
      toast.info("None of these tracks are saved yet.");
      return;
    }
    usePlayerStore.getState().setQueue(list, 0, { autoplay: true, context: c.kind === "liked" ? { type: "liked", id: null } : { type: c.kind, id: c.id }, source: { kind: "library" } });
    onPlay?.();
  };
  if (collections.length === 0) return <p className="text-sm text-muted-foreground">Nothing is saved for offline listening on this device.</p>;
  return (
    <ul className="grid gap-1" aria-label="Saved for offline listening">
      {collections.map((c) => (
        <li key={c.key} className="flex min-w-0 items-center gap-3 rounded-lg px-2 py-1.5 hover:bg-accent/60">
          <div className="grid min-w-0 flex-1">
            <span className="truncate text-sm font-medium">{c.name}</span>
            <span className="text-xs text-muted-foreground">
              {c.kind === "liked" ? "Liked Songs" : c.kind === "album" ? "Album" : "Playlist"} · {savedCount(c, new Set(sizes.keys()))} tracks
            </span>
          </div>
          <Button size="icon-sm" variant="ghost" aria-label={`Play ${c.name}`} onClick={() => void play(c)}>
            <Play aria-hidden />
          </Button>
        </li>
      ))}
    </ul>
  );
}

/** Shown while the browser is offline: what still works, and the saved music. */
export function OfflineBanner() {
  const { enabled, online, collections } = useOfflineStore();
  const [open, setOpen] = useState(false);
  if (online) return null;
  return (
    <>
      <div className="flex flex-wrap items-center justify-center gap-x-3 gap-y-1 bg-muted px-4 py-1.5 text-center text-sm" role="status" data-testid="offline-banner">
        <WifiOff className="size-4" aria-hidden />
        <span>{enabled && collections.length > 0 ? "You’re offline. Music saved on this device still plays; everything else is unavailable." : "You’re offline. Sonara needs a connection to load your library."}</span>
        {enabled && collections.length > 0 && (
          <button type="button" className="font-medium underline underline-offset-4" onClick={() => setOpen(true)}>
            Offline music
          </button>
        )}
      </div>
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent className="max-h-[85dvh] overflow-y-auto sm:max-w-md">
          <DialogHeader>
            <DialogTitle>Offline music</DialogTitle>
            <DialogDescription>Saved on this device.</DialogDescription>
          </DialogHeader>
          <OfflineMusicList onPlay={() => setOpen(false)} />
        </DialogContent>
      </Dialog>
    </>
  );
}

/** Opening the app with no connection: the saved music, without the library. */
export function OfflineShellContent() {
  return (
    <div className="grid gap-4">
      <div className="flex items-center gap-2 text-muted-foreground">
        <CloudOff className="size-5" aria-hidden />
        <p className="text-sm">You’re offline. The library needs a connection; music saved on this device plays.</p>
      </div>
      <OfflineMusicList />
    </div>
  );
}

/** Settings → Playback: quality, storage and the saved items. */
export function OfflineSettingsSection() {
  const { enabled, supported, unsupportedReason, collections, sizes } = useOfflineStore();
  const [quality, setQuality] = useState<OfflineQuality>("standard");
  const [clearing, setClearing] = useState(false);
  const words = useDeviceWords();
  useEffect(() => {
    queueMicrotask(() => setQuality(readOfflineQuality()));
  }, []);
  const estimate = useQuery({ queryKey: ["offline", "estimate", sizes.size], queryFn: storageEstimate, enabled: supported });
  const remove = useMutation({
    mutationFn: async (key: string) => {
      await removeCollection(key);
      await refreshOffline();
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t remove the offline copy.")),
  });
  const demo = useDemoRestriction("file_downloads");
  if (!enabled) {
    if (demo) return <DemoReason className="text-sm" />;
    return <p className="text-sm text-muted-foreground">Offline listening is turned off on this server.</p>;
  }
  if (!supported) return <p className="text-sm text-muted-foreground">{unsupportedReason}</p>;
  const used = totalBytes([...sizes.values()].map((size) => ({ size })));
  const map = new Map([...sizes].map(([k, v]) => [k, { size: v }]));
  return (
    <div className="grid gap-4" data-testid="offline-settings">
      <FormField label="Offline quality" hint="For new downloads on this device. Already saved music keeps its quality.">
        {(c) => (
          <SelectField
            {...c}
            className="max-w-xs"
            value={quality}
            onValueChange={(q: OfflineQuality) => {
              setQuality(q);
              writeOfflineQuality(q);
            }}
            options={OFFLINE_QUALITIES.map((q) => ({ value: q.value, label: `${q.label} · ${q.hint}` }))}
          />
        )}
      </FormField>
      <p className="text-sm" data-testid="offline-usage">
        Offline music uses <span className="font-medium">{formatStorage(used)}</span>
        {estimate.data?.quota ? ` of about ${formatStorage(estimate.data.quota)} ${words.software} allows` : ""}.
        {estimate.data && (estimate.data.persisted ? ` ${words.desktop ? "The app" : "The browser"} keeps it even when space runs low.` : ` ${words.desktop ? "The app" : "The browser"} may remove it when space runs low.`)}
      </p>
      {collections.length === 0 ? (
        <p className="text-sm text-muted-foreground">Nothing saved yet. Turn on “Available offline” on an album or playlist.</p>
      ) : (
        <ul className="grid gap-2" aria-label="Saved for offline listening">
          {collections.map((c) => (
            <li key={c.key} className="flex min-w-0 flex-wrap items-center gap-3 rounded-xl border bg-background/40 p-3">
              <div className="grid min-w-0 flex-1 basis-40">
                <span className="truncate text-sm font-medium">{c.name}</span>
                <span className="text-xs text-muted-foreground">
                  {savedCount(c, new Set(sizes.keys()))} of {c.trackIds.length} tracks · {formatStorage(collectionBytes(c, map))}
                </span>
              </div>
              <Button size="sm" variant="ghost" onClick={() => remove.mutate(c.key)} disabled={remove.isPending}>
                <Trash2 aria-hidden /> Remove
              </Button>
            </li>
          ))}
        </ul>
      )}
      {collections.length > 0 && (
        <div>
          <Button variant="outline" className="text-destructive hover:text-destructive" onClick={() => setClearing(true)}>
            <Trash2 aria-hidden /> Remove all
          </Button>
        </div>
      )}
      <ConfirmDialog
        open={clearing}
        onOpenChange={setClearing}
        title="Remove all offline music?"
        description="Everything saved on this device is deleted. Your library and playlists aren’t affected."
        confirmLabel="Remove all"
        destructive
        onConfirm={async () => {
          await removeAllOffline();
          await refreshOffline();
          toast.success("Offline music removed");
        }}
      />
    </div>
  );
}
