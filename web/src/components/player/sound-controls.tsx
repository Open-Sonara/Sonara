"use client";

import { useQuery } from "@tanstack/react-query";
import { Moon, SlidersHorizontal } from "lucide-react";
import Link from "next/link";
import { useEffect, useState } from "react";
import { SelectField } from "@/components/ui/fields";
import { Label } from "@/components/ui/label";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { tracksApi } from "@/lib/api/endpoints";
import { queryKeys } from "@/lib/api/query-keys";
import { EQ_PRESETS, SLEEP_OPTIONS, SPEEDS, qualityBadge, sleepRemaining, type NormalizationMode } from "@/lib/player/sound";
import { cn } from "@/lib/utils";
import { selectCurrentEntry, usePlayerStore } from "@/stores/player-store";
import { usePlaybackSettings } from "@/stores/playback-settings-store";
import { selectRemoteDevice, useConnectStore } from "@/stores/connect-store";
import { isHiRes, qualityShort } from "@/lib/player/bar-layout";
import { usePlaybackPrefs } from "./use-playback-prefs";

/** What is actually streamed for the current track ("FLAC 24/96", "Opus 160 kbps · transcoded"). */
export function StreamQualityBadge({ className }: { className?: string }) {
  const entry = usePlayerStore(selectCurrentEntry);
  const formats = usePlaybackSettings((s) => s.formats).join(",");
  const deviceId = useConnectStore((s) => s.deviceId);
  const remote = useConnectStore(selectRemoteDevice);
  const info = useQuery({
    queryKey: queryKeys.streamInfo(entry?.track.id ?? "", formats, deviceId),
    queryFn: ({ signal }) => tracksApi.streamInfo(entry!.track.id, { formats: formats || undefined, device_id: deviceId ?? undefined }, signal),
    enabled: Boolean(entry) && formats.length > 0,
    staleTime: 5 * 60_000,
    retry: false,
  });
  if (!entry || !info.data || remote) return null;
  const quality = { ...info.data, bit_depth: info.data.transcoded ? null : entry.track.bit_depth };
  // A quiet chip with the short form; never truncated (the player bar hides it when there's no room). The full
  // description ("FLAC 24/96 · Hi-Res lossless · the original file") is in the tooltip and the accessible name.
  const short = qualityShort(quality);
  const details = [qualityBadge(quality), isHiRes(quality) ? "Hi-Res lossless" : null, info.data.reason].filter(Boolean).join(" · ");
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <span
          tabIndex={0}
          aria-label={`Stream quality: ${details}`}
          className={cn(
            "inline-flex h-[1.125rem] shrink-0 items-center whitespace-nowrap rounded-[0.3rem] bg-muted px-1.5 text-[0.66rem] font-medium leading-none tabular-nums text-muted-foreground outline-none focus-visible:ring-2 focus-visible:ring-ring",
            className,
          )}
          data-testid="stream-quality"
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

/** Whether the sound settings differ from the usual (a speed, a sleep timer or an EQ preset is on). */
export function useSoundActive(): { active: boolean; sleeping: boolean } {
  const { prefs } = usePlaybackPrefs();
  const sleep = usePlaybackSettings((s) => s.sleep);
  return { active: prefs.speed !== 1 || sleep !== null || prefs.eq_preset !== "flat", sleeping: sleep !== null };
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
  const presetOptions = [...Object.entries(EQ_PRESETS).map(([value, p]) => ({ value, label: p.label })), ...(prefs.eq_preset === "custom" ? [{ value: "custom", label: "Custom" }] : [])];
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
        <div className="grid gap-1">
          <Label htmlFor="sound-eq" className="text-xs text-muted-foreground">
            Equalizer
          </Label>
          <SelectField
            id="sound-eq"
            value={prefs.eq_preset}
            onValueChange={(v) => v !== "custom" && update({ eq_preset: v, eq_gains: EQ_PRESETS[v].gains })}
            options={presetOptions}
            disabled={!ready}
          />
        </div>
        <div className="grid gap-1">
          <Label htmlFor="sound-norm" className="text-xs text-muted-foreground">
            Volume normalization
          </Label>
          <SelectField id="sound-norm" value={prefs.normalization} onValueChange={(normalization) => update({ normalization })} options={NORMALIZATION} disabled={!ready} />
        </div>
        <Link href="/settings/playback" className="text-xs font-medium text-muted-foreground underline-offset-4 hover:text-foreground hover:underline">
          Crossfade, preamp, 10-band EQ and more
        </Link>
    </>
  );
}
