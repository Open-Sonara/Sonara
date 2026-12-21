"use client";

import {
  Heart,
  ListPlus,
  Pause,
  Play,
  Repeat,
  Repeat1,
  Shuffle,
  SkipBack,
  SkipForward,
  Volume1,
  Volume2,
  VolumeX,
} from "lucide-react";
import { useId, useRef, useState, useSyncExternalStore, type ReactNode } from "react";
import { usesSoundProcessing, webAudioStopsInBackground } from "@/lib/player/sound";
import { useQuery } from "@tanstack/react-query";
import { tracksApi } from "@/lib/api/endpoints";
import { coveredPart, waveformKey, WAVEFORM_STALE_MS } from "@/lib/player/waveform";
import { resolveSeekStyle, seekWantsBars } from "@/lib/theme/components";
import { useAppearance } from "@/components/layout/theme-bridge";
import { ComponentFrame } from "@/components/modules/component-frame";
import { useComponentRef } from "@/components/modules/use-components";
import { useSeekMarkers } from "@/components/modules/slots";
import { SeekSlider } from "./waveform-seek";
import { sendRemoteCommand, toggleRemoteMute, useDisplayedTrack, useRemoteDevice, useRemotePosition, useRemoteState } from "@/components/connect/use-remote";
import type { RepeatMode } from "@/lib/player/types";
import { LikeButton } from "@/components/library/like-button";
import { dropdownKit } from "@/components/library/menu-kit";
import { AddToPlaylistItems } from "@/components/library/track-menu";
import { DropdownMenu, DropdownMenuContent, DropdownMenuLabel, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { Slider as SliderPrimitive } from "radix-ui";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { formatDuration } from "@/lib/utils/format";
import { cn } from "@/lib/utils";
import {
  selectCanNext,
  selectCurrentEntry,
  selectHasQueue,
  usePlayerStore,
} from "@/stores/player-store";

export const EMPTY_QUEUE_REASON = "Nothing is playing. Start a track to use playback controls.";
const REPEAT_ORDER: RepeatMode[] = ["off", "all", "one"];
const remoteIdleReason = (name: string) => `Nothing is playing on ${name}.`;

interface PlayerButtonProps {
  label: string;
  onClick?: () => void;
  disabled?: boolean;
  /** Read to assistive technology (and shown as tooltip) when disabled. */
  disabledReason?: string;
  pressed?: boolean;
  children: ReactNode;
  className?: string;
  variant?: "ghost" | "primary";
  size?: "sm" | "md" | "lg";
  tooltip?: string;
  testId?: string;
}

/**
 * Icon button for player controls. Disabled controls stay focusable with
 * `aria-disabled` and an explanation, so keyboard and screen reader users
 * learn why they do nothing.
 */
export function PlayerButton({
  label,
  onClick,
  disabled,
  disabledReason = EMPTY_QUEUE_REASON,
  pressed,
  children,
  className,
  variant = "ghost",
  size = "md",
  tooltip,
  testId,
}: PlayerButtonProps) {
  const reasonId = useId();
  const sizes = { sm: "size-8", md: "size-9", lg: "size-11" }[size];
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <button
          type="button"
          aria-label={label}
          aria-pressed={pressed}
          aria-disabled={disabled || undefined}
          aria-describedby={disabled ? reasonId : undefined}
          data-testid={testId}
          onClick={disabled ? undefined : onClick}
          className={cn(
            "relative grid shrink-0 touch-manipulation place-items-center rounded-full outline-none transition-[color,background-color,transform] duration-150",
            "focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background",
            sizes,
            variant === "primary"
              ? "bg-foreground text-background hover:scale-[1.04] active:scale-95"
              : "text-muted-foreground hover:bg-accent hover:text-foreground",
            pressed && variant === "ghost" && "text-brand-text hover:text-brand-text",
            disabled && "cursor-not-allowed opacity-45 hover:scale-100 hover:bg-transparent hover:text-muted-foreground active:scale-100",
            className,
          )}
        >
          {children}
          {pressed && variant === "ghost" && (
            <span aria-hidden className="absolute bottom-0.5 left-1/2 size-1 -translate-x-1/2 rounded-full bg-brand" />
          )}
          {disabled && (
            <span id={reasonId} className="sr-only">
              {disabledReason}
            </span>
          )}
        </button>
      </TooltipTrigger>
      <TooltipContent side="top" sideOffset={6}>
        {disabled ? disabledReason : (tooltip ?? label)}
      </TooltipContent>
    </Tooltip>
  );
}

export function PlayPauseButton({ size = "lg", className }: { size?: "md" | "lg"; className?: string }) {
  const hasQueue = usePlayerStore(selectHasQueue);
  const localPlaying = usePlayerStore((s) => s.isPlaying);
  const togglePlay = usePlayerStore((s) => s.togglePlay);
  const remote = useRemoteDevice();
  const remoteState = useRemoteState();
  const isPlaying = remote ? Boolean(remoteState?.playing) : localPlaying;
  const Icon = isPlaying ? Pause : Play;
  return (
    <PlayerButton
      label={isPlaying ? "Pause" : "Play"}
      tooltip={isPlaying ? "Pause (Space)" : "Play (Space)"}
      onClick={remote ? () => sendRemoteCommand("toggle") : togglePlay}
      disabled={remote ? !remoteState?.track_id : !hasQueue}
      disabledReason={remote ? remoteIdleReason(remote.name) : EMPTY_QUEUE_REASON}
      variant="primary"
      size={size}
      className={className}
      testId="player-play-pause"
    >
      <Icon className={cn(size === "lg" ? "size-5" : "size-4", !isPlaying && "translate-x-px")} fill="currentColor" aria-hidden />
    </PlayerButton>
  );
}

/** Previous, next, shuffle and repeat for this device's queue, or for the device that's playing (Connect). */
function useTransport() {
  const localHasQueue = usePlayerStore(selectHasQueue);
  const localCanNext = usePlayerStore(selectCanNext);
  const localShuffle = usePlayerStore((s) => s.shuffle);
  const localRepeat = usePlayerStore((s) => s.repeat);
  const remote = useRemoteDevice();
  const remoteState = useRemoteState();
  const local = usePlayerStore.getState();
  const hasQueue = remote ? Boolean(remoteState?.track_id) : localHasQueue;
  const canNext = remote ? hasQueue : localCanNext;
  const shuffle = remote ? Boolean(remoteState?.shuffle) : localShuffle;
  const repeat: RepeatMode = remote ? (remoteState?.repeat ?? "off") : localRepeat;
  const nextRepeat = REPEAT_ORDER[(REPEAT_ORDER.indexOf(repeat) + 1) % REPEAT_ORDER.length];
  return {
    hasQueue,
    canNext,
    shuffle,
    repeat,
    toggleShuffle: remote ? () => sendRemoteCommand("shuffle", !shuffle) : local.toggleShuffle,
    cycleRepeat: remote ? () => sendRemoteCommand("repeat", nextRepeat) : local.cycleRepeat,
    previous: remote ? () => sendRemoteCommand("previous") : local.previous,
    next: remote ? () => sendRemoteCommand("next") : local.next,
    idleReason: remote ? remoteIdleReason(remote.name) : EMPTY_QUEUE_REASON,
  };
}

export function PreviousButton({ size = "md" }: { size?: "sm" | "md" | "lg" }) {
  const { hasQueue, previous, idleReason } = useTransport();
  return (
    <PlayerButton label="Previous" tooltip="Previous (Shift+←)" onClick={previous} disabled={!hasQueue} disabledReason={idleReason} size={size} testId="player-previous">
      <SkipBack className="size-[1.1rem]" fill="currentColor" aria-hidden />
    </PlayerButton>
  );
}

export function NextButton({ size = "md" }: { size?: "sm" | "md" | "lg" }) {
  const { hasQueue, canNext, next, idleReason } = useTransport();
  return (
    <PlayerButton
      label="Next"
      tooltip="Next (Shift+→)"
      onClick={next}
      disabled={!canNext}
      disabledReason={hasQueue ? "This is the last track in the queue." : idleReason}
      size={size}
      testId="player-next"
    >
      <SkipForward className="size-[1.1rem]" fill="currentColor" aria-hidden />
    </PlayerButton>
  );
}

export function TransportControls({ className, compact = false }: { className?: string; compact?: boolean }) {
  const { hasQueue, shuffle, repeat, toggleShuffle, cycleRepeat, idleReason } = useTransport();
  const RepeatIcon = repeat === "one" ? Repeat1 : Repeat;
  const repeatLabel = { off: "Repeat: off", all: "Repeat: all", one: "Repeat: one track" }[repeat];

  return (
    <div className={cn("flex items-center justify-center gap-1.5 sm:gap-2", className)}>
      {!compact && (
        <PlayerButton
          label="Shuffle"
          pressed={shuffle}
          onClick={toggleShuffle}
          disabled={!hasQueue}
          disabledReason={idleReason}
          size="sm"
          tooltip={shuffle ? "Shuffle: on" : "Shuffle: off"}
        >
          <Shuffle className="size-4" aria-hidden />
        </PlayerButton>
      )}
      <PreviousButton />
      <PlayPauseButton />
      <NextButton />
      {!compact && (
        <PlayerButton
          label={repeatLabel}
          pressed={repeat !== "off"}
          onClick={cycleRepeat}
          disabled={!hasQueue}
          disabledReason={idleReason}
          size="sm"
        >
          <RepeatIcon className="size-4" aria-hidden />
        </PlayerButton>
      )}
    </div>
  );
}

export function SeekBar({ className }: { className?: string }) {
  const localHasQueue = usePlayerStore(selectHasQueue);
  const localTime = usePlayerStore((s) => s.currentTime);
  const storeDuration = usePlayerStore((s) => s.duration);
  const trackDurationMs = usePlayerStore((s) => selectCurrentEntry(s)?.track.duration_ms ?? 0);
  const localTrackId = usePlayerStore((s) => selectCurrentEntry(s)?.track.id ?? null);
  const localVirtual = usePlayerStore((s) => Boolean(selectCurrentEntry(s)?.track.segment));
  const localSeek = usePlayerStore((s) => s.seek);
  const remote = useRemoteDevice();
  const remoteState = useRemoteState();
  const remotePosition = useRemotePosition();
  const [dragValue, setDragValue] = useState<number | null>(null);
  const hasQueue = remote ? Boolean(remoteState?.track_id) : localHasQueue;
  const currentTime = remote ? remotePosition : localTime;
  const duration = remote ? (remoteState?.duration_ms ?? 0) / 1000 : storeDuration > 0 ? storeDuration : trackDurationMs / 1000;
  const seek = remote ? (seconds: number) => sendRemoteCommand("seek", Math.max(0, Math.round(seconds * 1000))) : localSeek;
  const value = Math.min(dragValue ?? currentTime, duration || 0);
  const hintId = useId();
  // Phase 26: the seek bar style comes from the theme and the person's overrides (Phase 25's waveform switch is the
  // "plain" override); a module's seek_bar component draws it when chosen and available.
  const { components } = useAppearance();
  const config = components.seek_bar;
  const moduleEntry = useComponentRef(config.style === "module" ? config.component : null, "seek_bar");
  const trackId = remote ? (remoteState?.track_id ?? null) : localTrackId;
  const virtual = remote ? false : localVirtual;
  const wantWaveform = seekWantsBars(config) && Boolean(trackId) && !virtual;
  const waveform = useQuery({
    queryKey: waveformKey(trackId ?? ""),
    queryFn: ({ signal }) => tracksApi.waveform(trackId!, signal),
    enabled: wantWaveform,
    staleTime: WAVEFORM_STALE_MS,
    gcTime: WAVEFORM_STALE_MS,
    retry: false,
  });
  const bars = wantWaveform && waveform.data?.bars?.length ? waveform.data.bars : null;
  const style = resolveSeekStyle(config, { hasBars: Boolean(bars), componentAvailable: Boolean(moduleEntry) });
  const markers = useSeekMarkers(trackId);
  const [pointerMs, setPointerMs] = useState<number | null>(null);
  const valueText = `${formatDuration(value)} of ${formatDuration(duration)}`;

  return (
    <div className={cn("flex w-full items-center gap-2", className)}>
      {/* Times in the UI font with tabular numerals, centred on the bar. */}
      <span className="w-10 shrink-0 text-right text-[0.7rem] leading-none tabular-nums text-muted-foreground" data-testid="seek-elapsed">
        {formatDuration(value)}
      </span>
      <SeekSlider
        className="flex-1"
        style={style}
        seek={config}
        bars={bars}
        covered={coveredPart(waveform.data)}
        value={value}
        max={duration}
        disabled={!hasQueue || duration <= 0}
        valueText={valueText}
        describedBy={!hasQueue ? hintId : undefined}
        onValueChange={setDragValue}
        onValueCommit={(v) => {
          seek(v);
          setDragValue(null);
        }}
        markers={markers}
        frame={style === "module" && moduleEntry ? <ComponentFrame entry={moduleEntry} pointerMs={pointerMs} className="h-full" /> : undefined}
        onPointer={style === "module" ? setPointerMs : undefined}
      />
      <span className="w-10 shrink-0 text-[0.7rem] leading-none tabular-nums text-muted-foreground" data-testid="seek-duration">{formatDuration(duration)}</span>
      {!hasQueue && (
        <span id={hintId} className="sr-only">
          {remote ? remoteIdleReason(remote.name) : EMPTY_QUEUE_REASON}
        </span>
      )}
    </div>
  );
}

/**
 * A slim 0–100 line in the seek bar's language: the text color on a muted track, the accent and a small round thumb
 * on hover or keyboard focus (always with touch, and a taller area to touch). The same Radix slider underneath
 * (arrow keys, Page Up/Down, Home/End).
 */
export function LineSlider({
  value,
  onValueChange,
  onValueCommit,
  disabled,
  label,
  valueText,
  className,
}: {
  value: number;
  onValueChange: (value: number) => void;
  onValueCommit?: (value: number) => void;
  disabled?: boolean;
  label: string;
  valueText: string;
  className?: string;
}) {
  return (
    <SliderPrimitive.Root
      min={0}
      max={100}
      step={1}
      value={[value]}
      disabled={disabled}
      onValueChange={([v]) => onValueChange(v)}
      onValueCommit={([v]) => onValueCommit?.(v)}
      className={cn("group/line relative flex h-4 shrink-0 cursor-pointer touch-none items-center select-none pointer-coarse:h-8 data-disabled:cursor-default data-disabled:opacity-50", className)}
      data-testid="line-slider"
    >
      <SliderPrimitive.Track className="relative h-1 grow overflow-hidden rounded-full bg-[var(--seek-rest)]">
        <SliderPrimitive.Range className="absolute h-full rounded-full bg-[var(--seek-played)] group-hover/line:bg-brand group-has-[:focus-visible]/line:bg-brand" />
      </SliderPrimitive.Track>
      <SliderPrimitive.Thumb
        aria-label={label}
        aria-valuetext={valueText}
        className="relative block size-3 rounded-full bg-foreground opacity-0 shadow-sm outline-none ring-ring/50 transition-opacity group-hover/line:opacity-100 focus-visible:opacity-100 pointer-coarse:opacity-100 focus-visible:ring-3 motion-reduce:transition-none after:absolute after:-inset-2"
      />
    </SliderPrimitive.Root>
  );
}

/**
 * Mute and the volume, as a slim line like the seek bar (the thumb shows on hover or keyboard focus). `slider`
 * false leaves only the mute button (the player bar moved the slider into "More"); `onlySlider` is that slider alone.
 */
const noSubscription = () => () => undefined;

/** iPhone and iPad playing without sound processing: a media element's volume is fixed there (the phone's buttons). */
function useFixedVolume(): boolean {
  return useSyncExternalStore(noSubscription, () => webAudioStopsInBackground() && !usesSoundProcessing(), () => false);
}

export function VolumeControl({ className, slider = true, onlySlider = false, sliderClassName = "w-[72px]" }: { className?: string; slider?: boolean; onlySlider?: boolean; sliderClassName?: string }) {
  const fixedVolume = useFixedVolume();
  const volume = usePlayerStore((s) => s.volume);
  const localMuted = usePlayerStore((s) => s.muted);
  const { setVolume, toggleMute } = usePlayerStore.getState();
  const remote = useRemoteDevice();
  const remoteState = useRemoteState();
  const [drag, setDrag] = useState<number | null>(null);
  const lastSent = useRef(0);
  const effective = remote ? (drag ?? remoteState?.volume ?? 1) : localMuted ? 0 : volume;
  const muted = remote ? effective === 0 : localMuted;
  const Icon = effective === 0 ? VolumeX : effective < 0.5 ? Volume1 : Volume2;
  // A remote device gets at most a few volume commands a second while dragging, then the final value.
  const onRemoteChange = (v: number) => {
    setDrag(v);
    const now = Date.now();
    if (now - lastSent.current >= 300) {
      lastSent.current = now;
      sendRemoteCommand("volume", v);
    }
  };
  return (
    <div className={cn("flex items-center gap-1", className)} data-testid="volume-control">
      {!onlySlider && (
      <PlayerButton
        label={muted ? "Unmute" : "Mute"}
        tooltip={muted ? "Unmute (M)" : "Mute (M)"}
        onClick={remote ? toggleRemoteMute : toggleMute}
        disabled={Boolean(remote && !remoteState)}
        disabledReason={remote ? remoteIdleReason(remote.name) : undefined}
        size="sm"
      >
        <Icon className="size-4" aria-hidden />
      </PlayerButton>
      )}
      {(slider || onlySlider) && fixedVolume && !remote && onlySlider && (
        <p className="text-xs text-muted-foreground" data-testid="fixed-volume">Use your device’s volume buttons.</p>
      )}
      {(slider || onlySlider) && !(fixedVolume && !remote) && (
      <LineSlider
        className={sliderClassName}
        value={Math.round(effective * 100)}
        disabled={Boolean(remote && !remoteState)}
        onValueChange={(v) => (remote ? onRemoteChange(v / 100) : setVolume(v / 100))}
        onValueCommit={(v) => {
          if (!remote) return;
          sendRemoteCommand("volume", v / 100);
          setDrag(null);
        }}
        label={remote ? `Volume on ${remote.name}` : "Volume"}
        valueText={`${Math.round(effective * 100)}%`}
      />
      )}
    </div>
  );
}

/** Heart for the current track (shared optimistic state with every track row). */
export function FavoriteButton({ size = "sm" }: { size?: "sm" | "md" }) {
  const { track } = useDisplayedTrack();
  if (!track) {
    return (
      <PlayerButton label="Add to Liked Songs" disabled size={size}>
        <Heart className="size-4" aria-hidden />
      </PlayerButton>
    );
  }
  return <LikeButton trackId={track.id} initial={track.liked ?? false} title={track.title} size={size} />;
}

/** "Add to playlist" for the current track. */
export function AddCurrentToPlaylist({ size = "sm" }: { size?: "sm" | "md" }) {
  const { track } = useDisplayedTrack();
  if (!track) {
    return (
      <PlayerButton label="Add to playlist" disabled size={size}>
        <ListPlus className="size-4" aria-hidden />
      </PlayerButton>
    );
  }
  return (
    <DropdownMenu>
      <DropdownMenuTrigger
        aria-label={`Add ${track.title} to a playlist`}
        className={cn(
          "grid shrink-0 place-items-center rounded-full text-muted-foreground outline-none transition-colors duration-150 hover:bg-accent hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring data-[state=open]:bg-accent",
          size === "sm" ? "size-8" : "size-9",
        )}
      >
        <ListPlus className="size-4" aria-hidden />
      </DropdownMenuTrigger>
      <DropdownMenuContent align="start" side="top" className="max-h-80 w-60 overflow-y-auto">
        <DropdownMenuLabel className="text-xs font-normal text-muted-foreground">Add to playlist</DropdownMenuLabel>
        <AddToPlaylistItems kit={dropdownKit} payload={{ track_ids: [track.id] }} label={track.title} />
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
