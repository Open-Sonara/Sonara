"use client";

import { Clapperboard, ListMusic, Maximize2, MicVocal, MonitorPlay, MoreHorizontal, Music2, Waves } from "lucide-react";
import { usePathname, useRouter } from "next/navigation";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { DevicePanel, DevicePicker } from "@/components/connect/device-picker";
import { useDisplayedTrack } from "@/components/connect/use-remote";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { Separator } from "@/components/ui/separator";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { useVideoLink, VideoToggle } from "@/components/videos/video-toggle";
import { useVizToggle, VisualizerToggle } from "@/components/visualizer/player/viz-toggle";
import { collapsedControls, type CollapsibleControl } from "@/lib/player/bar-layout";
import { closeVideo, openVideo } from "@/lib/videos/switch";
import { cn } from "@/lib/utils";
import { useConnectStore } from "@/stores/connect-store";
import { useLyricsPrefsStore } from "@/stores/lyrics-prefs-store";
import { selectHasQueue, usePlayerStore } from "@/stores/player-store";
import { useUiStore, type RightPanelTab } from "@/stores/ui-store";
import { useVideoStore } from "@/stores/video-store";
import { EMPTY_QUEUE_REASON, PlayerButton, VolumeControl } from "./player-controls";
import { SoundSettings, useSoundActive } from "./sound-controls";

/** The right panel's views the player bar opens; every one uses the same active style (accent icon and a dot). */
function usePanelToggle(tab: RightPanelTab) {
  const open = useUiStore((s) => s.rightPanelOpen && s.rightPanelTab === tab);
  const toggle = useUiStore((s) => s.toggleRightPanel);
  return { pressed: open, toggle: () => toggle(tab) };
}

/** The lyrics button: the side panel, or the full lyrics view (/lyrics), as the listener chose. */
function useLyricsToggle() {
  const panel = usePanelToggle("lyrics");
  const openIn = useLyricsPrefsStore((s) => s.prefs.open_in);
  const pathname = usePathname();
  const router = useRouter();
  if (openIn === "panel") return panel;
  const onPage = pathname === "/lyrics";
  return { pressed: onPage, toggle: () => (onPage ? router.back() : router.push("/lyrics")) };
}

function useBarState() {
  const localHasQueue = usePlayerStore(selectHasQueue);
  const { track } = useDisplayedTrack();
  const lyrics = track?.lyrics;
  return {
    hasQueue: localHasQueue || Boolean(track),
    lyricsLabel: lyrics === "synced" ? "Lyrics (synced)" : "Lyrics",
  };
}

/** A row in "More" for a control that didn't fit: the same icon, label and active style as its button. */
function MoreRow({ icon, label, pressed, disabled, onClick, testId }: { icon: ReactNode; label: string; pressed?: boolean; disabled?: boolean; onClick: () => void; testId?: string }) {
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={disabled}
      aria-pressed={pressed}
      className={cn(
        "flex w-full items-center gap-3 rounded-md px-2 py-1.5 text-left text-sm outline-none transition-colors hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring disabled:cursor-not-allowed disabled:opacity-45",
        pressed && "text-brand-text",
      )}
      data-testid={testId}
    >
      <span className="grid size-4 place-items-center [&_svg]:size-4">{icon}</span>
      <span className="min-w-0 flex-1 truncate">{label}</span>
      {pressed && <span aria-hidden className="size-1 rounded-full bg-brand" />}
    </button>
  );
}

/**
 * "More": the sound settings, and whatever didn't fit in the row (now playing view, devices, the volume slider,
 * full screen, the music video switch).
 */
function MoreMenu({ collapsed, hasQueue, devices }: { collapsed: ReadonlySet<CollapsibleControl>; hasQueue: boolean; devices: boolean }) {
  const [open, setOpen] = useState(false);
  const { active } = useSoundActive();
  const nowPlaying = usePanelToggle("now-playing");
  const setFullScreen = useUiStore((s) => s.setFullScreenPlayerOpen);
  const { trackId, link } = useVideoLink();
  const videoOn = useVideoStore((s) => (trackId ? s.active?.trackId === trackId : false));
  const viz = useVizToggle();
  const close = () => setOpen(false);
  const rows: ReactNode[] = [];
  if (collapsed.has("video") && trackId && link)
    rows.push(
      <MoreRow
        key="video"
        icon={videoOn ? <Music2 aria-hidden /> : <Clapperboard aria-hidden />}
        label={videoOn ? "Back to audio" : "Watch the music video"}
        pressed={videoOn}
        onClick={() => {
          if (videoOn) closeVideo(null, { resume: true });
          else openVideo(trackId, link);
          close();
        }}
      />,
    );
  if (collapsed.has("now-playing"))
    rows.push(<MoreRow key="np" icon={<MonitorPlay aria-hidden />} label="Now playing view" pressed={nowPlaying.pressed} onClick={nowPlaying.toggle} testId="more-now-playing" />);
  if (collapsed.has("visualizer") && viz.available)
    rows.push(
      <MoreRow
        key="viz"
        icon={<Waves aria-hidden />}
        label="Visualizer"
        pressed={viz.pressed}
        disabled={viz.disabled}
        onClick={() => {
          viz.toggle();
          close();
        }}
        testId="more-visualizer"
      />,
    );
  if (collapsed.has("fullscreen"))
    rows.push(
      <MoreRow
        key="fs"
        icon={<Maximize2 aria-hidden />}
        label="Full-screen player"
        disabled={!hasQueue}
        onClick={() => {
          setFullScreen(true);
          close();
        }}
        testId="more-fullscreen"
      />,
    );
  return (
    <Popover open={open} onOpenChange={setOpen}>
      <Tooltip>
        <TooltipTrigger asChild>
          <PopoverTrigger asChild>
            <button
              type="button"
              aria-label="More player options"
              className={cn(
                "relative grid size-8 shrink-0 place-items-center rounded-full text-muted-foreground outline-none transition-colors duration-150 hover:bg-accent hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring data-[state=open]:bg-accent",
                active && "text-brand-text hover:text-brand-text",
              )}
              data-testid="player-more"
            >
              <MoreHorizontal className="size-4" aria-hidden />
              {active && <span aria-hidden className="absolute bottom-0.5 left-1/2 size-1 -translate-x-1/2 rounded-full bg-brand" />}
            </button>
          </PopoverTrigger>
        </TooltipTrigger>
        <TooltipContent side="top" sideOffset={6}>
          {active ? "More: sound settings are on" : "More"}
        </TooltipContent>
      </Tooltip>
      <PopoverContent
        align="end"
        side="top"
        collisionPadding={8}
        className="grid max-h-(--radix-popover-content-available-height) w-[min(19rem,calc(100vw-2rem))] gap-3 overflow-y-auto overscroll-contain"
        data-testid="player-more-popover"
      >
        {rows.length > 0 && <div className="-mx-1 grid gap-0.5">{rows}</div>}
        {collapsed.has("volume-slider") && (
          <div className="grid gap-1.5">
            <p className="text-xs text-muted-foreground">Volume</p>
            <VolumeControl onlySlider sliderClassName="w-full" className="w-full" />
          </div>
        )}
        {collapsed.has("devices") && devices && (
          <div className="-mx-2 grid gap-1">
            <DevicePanel onDone={close} />
          </div>
        )}
        {(rows.length > 0 || collapsed.has("volume-slider") || (collapsed.has("devices") && devices)) && <Separator />}
        <div className="grid gap-3" data-testid="sound-popover">
          <SoundSettings />
        </div>
      </PopoverContent>
    </Popover>
  );
}

/**
 * The player bar's right-hand controls, in groups with one button size and equal gaps: [video, Now playing,
 * Lyrics, Queue] · [Devices] · [Volume] · [Visualizer, Full screen, More]. It measures its own width and moves the less-used
 * controls into "More" when they don't fit, so nothing clips or wraps ("Now playing view" first, the Visualizer last of all).
 */
export function PlayerExtras() {
  const ref = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(Number.POSITIVE_INFINITY);
  useEffect(() => {
    const el = ref.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(([entry]) => setWidth(entry.contentRect.width));
    observer.observe(el);
    return () => observer.disconnect();
  }, []);
  const { hasQueue, lyricsLabel } = useBarState();
  const { link } = useVideoLink();
  const devices = useConnectStore((s) => s.status) !== "off";
  const visualizer = useVizToggle().available;
  const collapsed = collapsedControls(width, { video: Boolean(link), devices, visualizer });
  const nowPlaying = usePanelToggle("now-playing");
  const lyrics = useLyricsToggle();
  const queue = usePanelToggle("queue");
  const setFullScreen = useUiStore((s) => s.setFullScreenPlayerOpen);

  return (
    <div ref={ref} className="flex min-w-0 items-center justify-end gap-2.5" data-pb-extras data-collapsed={[...collapsed].join(" ") || undefined}>
      <div className="flex items-center gap-1" role="group" aria-label="Views">
        <VideoToggle hidden={collapsed.has("video")} />
        {!collapsed.has("now-playing") && (
          <PlayerButton label="Now playing view" pressed={nowPlaying.pressed} onClick={nowPlaying.toggle} size="sm" testId="player-now-playing-toggle">
            <MonitorPlay className="size-4" aria-hidden />
          </PlayerButton>
        )}
        <PlayerButton label={lyricsLabel} pressed={lyrics.pressed} onClick={lyrics.toggle} disabled={!hasQueue} disabledReason={EMPTY_QUEUE_REASON} size="sm" testId="player-lyrics-toggle">
          <MicVocal className="size-4" aria-hidden />
        </PlayerButton>
        <PlayerButton label="Queue" pressed={queue.pressed} onClick={queue.toggle} size="sm" testId="player-queue-toggle">
          <ListMusic className="size-4" aria-hidden />
        </PlayerButton>
      </div>
      {devices && !collapsed.has("devices") && <DevicePicker />}
      <VolumeControl slider={!collapsed.has("volume-slider")} />
      <div className="flex items-center gap-1">
        {!collapsed.has("visualizer") && <VisualizerToggle />}
        {!collapsed.has("fullscreen") && (
          <PlayerButton label="Full-screen player" onClick={() => setFullScreen(true)} disabled={!hasQueue} size="sm">
            <Maximize2 className="size-4" aria-hidden />
          </PlayerButton>
        )}
        <MoreMenu collapsed={collapsed} hasQueue={hasQueue} devices={devices} />
      </div>
    </div>
  );
}
