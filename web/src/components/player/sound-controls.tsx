"use client";

import { useQuery } from "@tanstack/react-query";
import { Moon, SlidersHorizontal } from "lucide-react";
import Link from "next/link";
import { useEffect, useState } from "react";
import { useDefaultEq } from "@/components/equalizer/use-equalizer";
import { SelectField } from "@/components/ui/fields";
import { Label } from "@/components/ui/label";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { Switch } from "@/components/ui/switch";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { tracksApi } from "@/lib/api/endpoints";
import { isApiError } from "@/lib/api/errors";
import type { TrackEq } from "@/lib/api/types";
import { queryKeys } from "@/lib/api/query-keys";
import { EQ_PRESETS, SAVED_PRESET, SLEEP_OPTIONS, SPEEDS, connectionMetered, currentConnection, matchEqPreset, qualityBadge, qualityNotes, sleepRemaining, withDeliveredDepth, type NormalizationMode } from "@/lib/player/sound";
import { requestTrackEqs, useTrackEqStore } from "@/lib/player/track-eq";
import { useEqDialogStore } from "@/stores/eq-dialog-store";
import { cn } from "@/lib/utils";
import { selectCurrentEntry, usePlayerStore } from "@/stores/player-store";
import { usePlaybackSettings } from "@/stores/playback-settings-store";
import { selectRemoteDevice, useConnectStore } from "@/stores/connect-store";
import { qualityShort } from "@/lib/player/bar-layout";
import { noteStreamInfoError, rememberStreamLimits } from "@/lib/player/stream-recovery";
import { usePlaybackPrefs } from "./use-playback-prefs";

/**
 * What is actually streamed for the current track ("FLAC 24/96", "Opus 160 kbps · transcoded"). Phase 36: from the
 * asset really sent (another version on a fallback), never "lossless" for a lossy delivery, Hi-Res only for lossless.
 */
export function StreamQualityBadge({ className }: { className?: string }) {
  const entry = usePlayerStore(selectCurrentEntry);
  const formats = usePlaybackSettings((s) => s.formats).join(",");
  const deviceId = useConnectStore((s) => s.deviceId);
  const remote = useConnectStore(selectRemoteDevice);
  // The same `metered=` the player's stream URLs carry, so the badge describes what they get.
  const metered = connectionMetered(currentConnection());
  const info = useQuery({
    queryKey: [...queryKeys.streamInfo(entry?.track.id ?? "", formats, deviceId), metered],
    queryFn: ({ signal }) => tracksApi.streamInfo(entry!.track.id, { formats: formats || undefined, device_id: deviceId ?? undefined, metered: metered || undefined }, signal),
    enabled: Boolean(entry) && formats.length > 0,
    staleTime: 5 * 60_000,
    retry: false,
  });
  // Phase 34: the player learns the server's playback limits (whether to preload the next track) from here.
  useEffect(() => rememberStreamLimits(info.data), [info.data]);
  useEffect(() => noteStreamInfoError(isApiError(info.error) ? info.error : null), [info.error]);
  if (!entry || !info.data || remote) return null;
  const quality = withDeliveredDepth(info.data, entry.track.bit_depth);
  // A quiet chip with the short form; never truncated (the player bar hides it when there's no room). The full
  // description ("FLAC 24/96 · Hi-Res lossless · the original file") is in the tooltip and the accessible name.
  const short = qualityShort(quality);
  const details = [qualityBadge(quality), ...qualityNotes(quality), info.data.reason].filter(Boolean).join(" · ");
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <span
          tabIndex={0}
          aria-label={`Stream quality: ${details}`}
          className={cn(
            "inline-flex h-[1.125rem] shrink-0 items-center whitespace-nowrap rounded-[0.3rem] bg-muted px-1.5 text-[0.66rem] font-medium leading-none tabular-nums text-muted-foreground outline-none focus-visible:ring-2 focus-visible:ring-ring",
            // Phase 36: another version than the preferred one is playing (the tooltip says why).
            info.data.fallback && "bg-warning/15 text-foreground",
            className,
          )}
          data-testid="stream-quality"
          data-fallback={info.data.fallback ? "true" : undefined}
        >
          {short}
        </span>
      </TooltipTrigger>
      <TooltipContent>{details.charAt(0).toUpperCase() + details.slice(1)}</TooltipContent>
    </Tooltip>
  );
}

const NORMALIZATION: { value: NormalizationMode; label: string }[] = [
  { value: "off", label: "Off" },
  { value: "track", label: "Per track" },
  { value: "album", label: "Per album (on album playback)" },
];

/** Sleep timer select; shows the time left while running. */
export function SleepTimerField({ id }: { id?: string }) {
  const sleep = usePlaybackSettings((s) => s.sleep);
  const setSleep = usePlaybackSettings((s) => s.setSleep);
  const current = usePlayerStore(selectCurrentEntry);
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (sleep?.kind !== "minutes") return;
    const t = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(t);
  }, [sleep]);
  const value = !sleep ? "off" : sleep.kind === "track" ? "track" : String(sleep.minutes);
  const options = [
    { value: "off", label: "Off" },
    ...SLEEP_OPTIONS.map((m) => ({ value: String(m), label: `${m} minutes` })),
    { value: "track", label: "End of this track" },
  ];
  return (
    <div className="grid gap-1">
      <SelectField
        id={id}
        aria-label="Sleep timer"
        value={value}
        onValueChange={(v) => {
          if (v === "off") setSleep(null);
          else if (v === "track") setSleep(current ? { kind: "track", uid: current.uid } : null);
          else setSleep({ kind: "minutes", minutes: Number(v), endsAt: Date.now() + Number(v) * 60_000 });
        }}
        options={options}
      />
      {sleep?.kind === "minutes" && <span className="text-xs text-muted-foreground" aria-live="polite">{sleepRemaining(sleep, now)}, then playback fades out</span>}
      {sleep?.kind === "track" && <span className="text-xs text-muted-foreground">Stops when the current track ends</span>}
    </div>
  );
}

/** Whether the sound settings differ from the usual (a speed, a sleep timer, an EQ curve or the song's own EQ is on). */
export function useSoundActive(): { active: boolean; sleeping: boolean } {
  const { prefs } = usePlaybackPrefs();
  const sleep = usePlaybackSettings((s) => s.sleep);
  const trackId = usePlayerStore((s) => selectCurrentEntry(s)?.track.id ?? null);
  const songEq = useTrackEqStore((s) => (trackId ? s.byTrack[trackId] : undefined));
  const eqOn = prefs.eq.enabled && (matchEqPreset(prefs.eq) !== "flat" || Boolean(songEq));
  return { active: prefs.speed !== 1 || sleep !== null || eqOn, sleeping: sleep !== null };
}

/** What the playing song uses, for the sound menu. */
export function songEqStatus(eq: Pick<TrackEq, "mode"> | null | undefined, failed = false): string {
  if (eq === undefined) return failed ? "This song plays with the default EQ (its own couldn’t be checked)." : "Checking this song’s EQ…";
  if (eq === null) return "This song uses the default EQ.";
  return eq.mode === "replace" ? "This song uses its own EQ instead of the default." : "This song uses its own EQ on top of the default.";
}

/** The equalizer in the sound menu: on/off, a preset, what the playing song uses, and the way to the full editor. */
function EqualizerQuick() {
  const { eq, ready, presets, setFlags, applyPreset } = useDefaultEq();
  const entry = usePlayerStore(selectCurrentEntry);
  const trackId = entry?.track.id ?? null;
  const songEq = useTrackEqStore((s) => (trackId ? s.byTrack[trackId] : undefined));
  const failed = useTrackEqStore((s) => Boolean(trackId && s.failed[trackId]));
  const show = useEqDialogStore((s) => s.show);
  useEffect(() => {
    if (trackId) requestTrackEqs([trackId]);
  }, [trackId]);
  const key = matchEqPreset(eq, presets);
  const options = [
    ...Object.entries(EQ_PRESETS).map(([value, p]) => ({ value, label: p.label })),
    ...presets.map((p) => ({ value: `${SAVED_PRESET}${p.id}`, label: p.name })),
    ...(key === "custom" ? [{ value: "custom", label: "Custom" }] : []),
  ];
  const link = "text-left text-xs font-medium text-muted-foreground underline underline-offset-4 outline-none hover:text-foreground focus-visible:rounded-sm focus-visible:ring-2 focus-visible:ring-ring";
  return (
    <div className="grid gap-1.5" data-testid="sound-eq">
      <div className="flex items-center justify-between gap-2">
        <Label htmlFor="sound-eq" className="text-xs text-muted-foreground">
          Equalizer
        </Label>
        <span className="flex items-center gap-2">
          <Label htmlFor="sound-eq-on" className="text-xs text-muted-foreground">
            {eq.enabled ? "On" : "Off"}
          </Label>
          <Switch id="sound-eq-on" size="sm" checked={eq.enabled} onCheckedChange={(enabled) => setFlags({ enabled })} disabled={!ready} aria-label="Equalizer on" />
        </span>
      </div>
      <SelectField id="sound-eq" value={key} onValueChange={(v) => v !== "custom" && applyPreset(v)} options={options} disabled={!ready} />
      {entry && (
        <p className="text-xs text-muted-foreground" data-testid="song-eq-status">
          {songEqStatus(songEq, failed)}
          {songEq && !eq.enabled ? " It isn’t heard while the equalizer is off." : ""}
        </p>
      )}
      <div className="flex flex-wrap gap-x-3 gap-y-1">
        <button type="button" className={link} onClick={() => show(null)} data-testid="open-equalizer">
          Open the equalizer
        </button>
        {entry && (
          <button type="button" className={link} onClick={() => show({ trackId: entry.track.id, title: entry.track.title })} data-testid="edit-song-eq">
            {songEq ? "Edit this song’s EQ" : "Give this song its own EQ"}
          </button>
        )}
      </div>
    </div>
  );
}

/** Speed, sleep timer, normalization and EQ preset in the player. */
export function SoundMenu({ size = "sm" }: { size?: "sm" | "md" }) {
  const { active, sleeping } = useSoundActive();
  return (
    <Popover>
      <PopoverTrigger asChild>
        <button
          type="button"
          aria-label="Sound settings"
          title="Sound settings"
          data-testid="sound-menu"
          className={cn(
            "relative grid shrink-0 place-items-center rounded-full text-muted-foreground outline-none transition-colors duration-150 hover:bg-accent hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring",
            size === "sm" ? "size-8" : "size-9",
            active && "text-brand-text hover:text-brand-text",
          )}
        >
          {sleeping ? <Moon className="size-4" aria-hidden /> : <SlidersHorizontal className="size-4" aria-hidden />}
          {active && <span aria-hidden className="absolute bottom-0.5 left-1/2 size-1 -translate-x-1/2 rounded-full bg-brand" />}
        </button>
      </PopoverTrigger>
      <PopoverContent align="end" className="grid w-[min(18rem,calc(100vw-2rem))] gap-3" data-testid="sound-popover">
        <SoundSettings />
      </PopoverContent>
    </Popover>
  );
}

/** The sound settings themselves (the full-screen player's Sound popover, and the player bar's "More"). */
export function SoundSettings() {
  const { prefs, update, ready } = usePlaybackPrefs();
  return (
    <>
        <p className="text-sm font-semibold">Sound</p>
        <div className="grid gap-1">
          <Label htmlFor="sound-speed" className="text-xs text-muted-foreground">
            Speed (pitch kept)
          </Label>
          <SelectField id="sound-speed" value={String(prefs.speed)} onValueChange={(v) => update({ speed: Number(v) })} options={SPEEDS.map((s) => ({ value: String(s), label: `${s}×` }))} disabled={!ready} />
        </div>
        <div className="grid gap-1">
          <Label htmlFor="sound-sleep" className="text-xs text-muted-foreground">
            Sleep timer
          </Label>
          <SleepTimerField id="sound-sleep" />
        </div>
        <EqualizerQuick />
        <div className="grid gap-1">
          <Label htmlFor="sound-norm" className="text-xs text-muted-foreground">
            Volume normalization
          </Label>
          <SelectField id="sound-norm" value={prefs.normalization} onValueChange={(normalization) => update({ normalization })} options={NORMALIZATION} disabled={!ready} />
        </div>
        <Link href="/settings/playback" className="text-xs font-medium text-muted-foreground underline-offset-4 hover:text-foreground hover:underline">
          Crossfade, normalization preamp and more
        </Link>
    </>
  );
}
