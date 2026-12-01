"use client";

import { useQuery } from "@tanstack/react-query";
import { Trash2 } from "lucide-react";
import { useState, useSyncExternalStore } from "react";
import { toast } from "sonner";
import { DemoReason } from "@/components/demo/demo-reason";
import { SettingsSection } from "@/components/settings/settings-section";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { SelectField } from "@/components/ui/fields";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Label } from "@/components/ui/label";
import { Skeleton } from "@/components/ui/skeleton";
import { Switch } from "@/components/ui/switch";
import { formatStorage } from "@/lib/admin/admin";
import { useAuth } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { useDemoRestriction } from "@/lib/auth/use-demo";
import { useDeviceWords } from "@/lib/desktop/use-device-words";
import { usePlaylistsIndex } from "@/lib/library/use-playlists";
import { requestPersist, storageEstimate } from "@/lib/offline/offline";
import {
  STREAM_CACHE_AGES_DAYS,
  STREAM_CACHE_FREE_MB,
  STREAM_CACHE_SIZES_MB,
  clearStreamCache,
  streamCacheSupport,
  type StreamCacheConfig,
  type StreamCachePolicy,
} from "@/lib/offline/stream-cache";
import { currentConnection } from "@/lib/player/sound";
import { useStreamCacheStore } from "@/stores/stream-cache-store";
import { refreshStreamCacheUsage } from "./stream-cache";

const MB = 1024 * 1024;

const POLICIES: { value: StreamCachePolicy; label: string }[] = [
  { value: "lru", label: "Least recently played" },
  { value: "frequent", label: "Least often played" },
  { value: "recent", label: "Oldest kept" },
];

const KEEP: { value: StreamCacheConfig["keep"]; label: string }[] = [
  { value: "all", label: "Every track you play" },
  { value: "protected", label: "Only protected tracks" },
];

const QUALITY: { value: StreamCacheConfig["quality"]; label: string }[] = [
  { value: "any", label: "Any quality" },
  { value: "compressed", label: "Compressed files only" },
];

const ageLabel = (days: number) => (days === 0 ? "No limit" : days === 365 ? "1 year" : `${days} days`);

/** The options plus the current value when it isn't one of them (a value saved by another version). */
function withCurrent<T extends number>(values: readonly T[], current: number, label: (v: number) => string): { value: string; label: string }[] {
  const list: number[] = values.includes(current as T) ? [...values] : [...values, current].sort((a, b) => a - b);
  return list.map((v) => ({ value: String(v), label: label(v) }));
}

// ----- what the browser reports (read on the client only) -----

function subscribeController(onChange: () => void): () => void {
  const container = navigator.serviceWorker;
  if (!container) return () => undefined;
  container.addEventListener("controllerchange", onChange);
  return () => container.removeEventListener("controllerchange", onChange);
}

function subscribeConnection(onChange: () => void): () => void {
  const connection = currentConnection() as (EventTarget & object) | null;
  connection?.addEventListener?.("change", onChange);
  return () => connection?.removeEventListener?.("change", onChange);
}

/** "wifi", "cellular", "saveData", "" (reported without a type) or null (not reported). */
function connectionSnapshot(): string | null {
  const c = currentConnection();
  if (!c) return null;
  if (c.saveData) return "saveData";
  return c.type && c.type !== "unknown" ? c.type : "";
}

function connectionText(snapshot: string | null, software: string): string {
  if (snapshot === null || snapshot === "") return `${software} doesn’t report the connection type, so these two settings change nothing here.`;
  if (snapshot === "saveData") return `${software} reports Data Saver on.`;
  const names: Record<string, string> = { wifi: "Wi-Fi", cellular: "a cellular connection", ethernet: "Ethernet", bluetooth: "a Bluetooth connection", wimax: "WiMAX", none: "no connection" };
  return `${software} reports ${names[snapshot] ?? `a connection of type “${snapshot}”`}.`;
}

// ----- the section -----

/** Settings → Playback: the streaming cache (Phase 34). */
export function StreamCacheSettings() {
  return (
    <SettingsSection
      id="streaming-cache"
      title="Streaming cache"
      description="Keeps music you play on this device, so playing it again doesn’t download it again, and it plays when the server can’t be reached. Unlike offline listening, Sonara chooses what stays and removes tracks when the cache is full."
    >
      <StreamCacheFields />
    </SettingsSection>
  );
}

function StreamCacheFields() {
  const { user, features } = useAuth();
  const { account, config, pinned, usage, update } = useStreamCacheStore();
  // The server's switch for keeping music on devices (offline listening) covers the streaming cache too.
  const allowed = Boolean(features?.offline_downloads) && hasPermission(user, "library.stream");
  const words = useDeviceWords();
  const demo = useDemoRestriction("file_downloads");
  const support = streamCacheSupport();
  const controlled = useSyncExternalStore(subscribeController, () => Boolean(navigator.serviceWorker?.controller), () => true);
  const connection = useSyncExternalStore(subscribeConnection, connectionSnapshot, () => null);
  const [clearing, setClearing] = useState(false);
  const estimate = useQuery({ queryKey: ["stream-cache", "estimate", usage.bytes], queryFn: storageEstimate, enabled: support.supported && config.enabled });
  const playlists = usePlaylistsIndex();

  if (!allowed) {
    if (demo) return <DemoReason className="text-sm" />;
    return <p className="text-sm text-muted-foreground">Offline listening is turned off on this server, and with it the streaming cache.</p>;
  }
  if (!support.supported) return <p className="text-sm text-muted-foreground">{support.reason}</p>;
  // This device's settings for the account are read by the StreamCacheManager.
  if (!account || account !== user?.id) return <Skeleton className="h-10" />;

  const Software = words.desktop ? "This app" : "Your browser";
  const togglePlaylist = (id: string, on: boolean) => update({ playlists: on ? [...config.playlists, id] : config.playlists.filter((p) => p !== id) });

  return (
    <div className="grid gap-4" data-testid="stream-cache-settings">
      <SwitchRow
        className="pt-0"
        title="Keep music you play"
        description="Whole files streamed through this Sonara server are kept while they play. Turning this off deletes what the cache holds."
        control={(p) => <Switch {...p} checked={config.enabled} onCheckedChange={(enabled) => update({ enabled })} />}
      />
      {config.enabled && (
        <>
          {!controlled && <p className="rounded-xl bg-muted/60 p-3 text-sm text-muted-foreground">Nothing is kept from this tab until Sonara’s service worker runs in it: reload the page.</p>}
          <p className="text-sm" aria-live="polite" data-testid="stream-cache-usage">
            The streaming cache holds{" "}
            <span className="font-medium">
              {usage.trackIds.length} {usage.trackIds.length === 1 ? "track" : "tracks"} · {formatStorage(usage.bytes)}
            </span>{" "}
            of {formatStorage(config.maxMb * MB)}.
            {estimate.data &&
              (estimate.data.persisted ? ` ${Software} keeps Sonara’s data even when space runs low.` : ` ${Software} may delete it when space runs low.`)}
          </p>
          <div className="grid min-w-0 gap-4 sm:grid-cols-2">
            <FormField label="Maximum size">
              {(c) => <SelectField {...c} value={String(config.maxMb)} onValueChange={(v) => update({ maxMb: Number(v) })} options={withCurrent(STREAM_CACHE_SIZES_MB, config.maxMb, (mb) => formatStorage(mb * MB))} />}
            </FormField>
            <FormField label="Remove tracks not played for" hint="Protected tracks stay.">
              {(c) => <SelectField {...c} value={String(config.maxAgeDays)} onValueChange={(v) => update({ maxAgeDays: Number(v) })} options={withCurrent(STREAM_CACHE_AGES_DAYS, config.maxAgeDays, ageLabel)} />}
            </FormField>
            <FormField label="Keep this much space free" hint={`Space ${words.software} still lets Sonara use. When less is left, nothing new is kept and the cache shrinks.`}>
              {(c) => (
                <SelectField
                  {...c}
                  value={String(config.minFreeMb)}
                  onValueChange={(v) => update({ minFreeMb: Number(v) })}
                  options={withCurrent(STREAM_CACHE_FREE_MB, config.minFreeMb, (mb) => (mb === 0 ? "No minimum" : formatStorage(mb * MB)))}
                />
              )}
            </FormField>
            <FormField label="When the cache is full, remove first" hint="Protected tracks are removed last.">
              {(c) => <SelectField {...c} value={config.policy} onValueChange={(policy) => update({ policy })} options={POLICIES} />}
            </FormField>
            <FormField label="What to keep">
              {(c) => <SelectField {...c} value={config.keep} onValueChange={(keep) => update({ keep })} options={KEEP} />}
            </FormField>
            <FormField label="Quality" hint="Compressed files only leaves out lossless files (FLAC, WAV, AIFF), which are large.">
              {(c) => <SelectField {...c} value={config.quality} onValueChange={(quality) => update({ quality })} options={QUALITY} />}
            </FormField>
          </div>

          <fieldset className="grid gap-1.5" data-testid="stream-cache-protected">
            <legend className="pb-1 text-sm font-medium">Protected tracks</legend>
            <p className="text-xs text-muted-foreground">
              Removed last when space is needed, and the only tracks kept with “Only protected tracks”. {pinned.length} {pinned.length === 1 ? "track is" : "tracks are"} kept by hand
              (“Keep in streaming cache” in a track’s menu).
            </p>
            <SwitchRow title="Liked Songs" control={(p) => <Switch {...p} checked={config.favorites} onCheckedChange={(favorites) => update({ favorites })} />} />
            <fieldset className="grid gap-1.5">
              <legend className="pb-1 text-sm font-medium">Playlists</legend>
              {playlists.isPending ? (
                <Skeleton className="h-8" />
              ) : (playlists.data?.playlists ?? []).length === 0 ? (
                <p className="text-sm text-muted-foreground">No playlists yet.</p>
              ) : (
                <div className="grid max-h-60 gap-x-3 gap-y-3 overflow-y-auto py-1 sm:grid-cols-2">
                  {(playlists.data?.playlists ?? []).map((pl) => (
                    <div key={pl.id} className="flex min-w-0 items-center gap-2">
                      <Checkbox id={`stream-cache-pl-${pl.id}`} checked={config.playlists.includes(pl.id)} onCheckedChange={(v) => togglePlaylist(pl.id, v === true)} />
                      <Label htmlFor={`stream-cache-pl-${pl.id}`} className="min-w-0 truncate font-normal">
                        {pl.name}
                      </Label>
                    </div>
                  ))}
                </div>
              )}
            </fieldset>
          </fieldset>

          <fieldset className="grid gap-1.5">
            <legend className="pb-1 text-sm font-medium">Connection</legend>
            <SwitchRow title="Only on Wi-Fi" description="Nothing new is kept on other connections (Ethernet counts as Wi-Fi)." control={(p) => <Switch {...p} checked={config.wifiOnly} onCheckedChange={(wifiOnly) => update({ wifiOnly })} />} />
            <SwitchRow
              title="Not on metered connections"
              description="Nothing new is kept on a cellular connection or with Data Saver on."
              control={(p) => <Switch {...p} checked={config.avoidMetered} onCheckedChange={(avoidMetered) => update({ avoidMetered })} />}
            />
            <p className="text-xs text-muted-foreground" data-testid="stream-cache-connection">
              {connectionText(connection, Software)}
            </p>
          </fieldset>

          <ul className="grid list-disc gap-1 pl-4 text-xs text-muted-foreground">
            <li>Only music streamed through this Sonara server is kept. Tracks the server streams straight from a storage location aren’t.</li>
            <li>A kept track plays from this device after the server confirms the file hasn’t changed; a changed file is downloaded again.</li>
            <li>
              {Software} can delete site data when the device runs low on space, unless it agreed to keep it. Safari deletes the data of sites not added to the Home Screen after
              about seven days without a visit.
            </li>
            <li>Signing out deletes the streaming cache and these settings on this device.</li>
          </ul>

          <div className="flex flex-wrap gap-2">
            {estimate.data && !estimate.data.persisted && (
              <Button
                variant="outline"
                onClick={async () => {
                  const granted = await requestPersist();
                  void estimate.refetch();
                  if (granted) toast.success(`${Software} will keep Sonara’s data when space runs low.`);
                  else toast.info(`${Software} didn’t agree to keep Sonara’s data. It may still delete it when space runs low.`);
                }}
              >
                Ask {words.software} to keep it
              </Button>
            )}
            <Button variant="outline" className="text-destructive hover:text-destructive" onClick={() => setClearing(true)} disabled={usage.entries === 0}>
              <Trash2 aria-hidden /> Clear streaming cache
            </Button>
          </div>
          <ConfirmDialog
            open={clearing}
            onOpenChange={setClearing}
            title="Clear the streaming cache?"
            description="Music the streaming cache kept on this device is deleted. Offline downloads, your library and your playlists aren’t affected."
            confirmLabel="Clear"
            destructive
            onConfirm={async () => {
              await clearStreamCache(account);
              await refreshStreamCacheUsage();
              toast.success("Streaming cache cleared");
            }}
          />
        </>
      )}
    </div>
  );
}
