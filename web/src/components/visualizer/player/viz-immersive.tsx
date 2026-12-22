"use client";

/**
 * Sonara Visualizer (Phase 44): immersive listening. The picture on the whole screen (the browser's full screen where it
 * can; on iPhone it fills the page), with controls that step back after three seconds without movement and come back on
 * a move, a touch or a key. They stay while one of them has the keyboard's focus or a menu is open. Television layout from
 * 1920 px. Escape leaves the browser's full screen first, then immersive (`fullscreenchange`, VW39).
 */
import { ChevronLeft, ChevronRight, Info, ListMusic, Maximize, MicVocal, Minimize, SunMedium, X, GalleryHorizontal } from "lucide-react";
import { Dialog as DialogPrimitive } from "radix-ui";
import { useCallback, useEffect, useRef, useState } from "react";
import { Artwork } from "@/components/player/artwork";
import { PlayerButton, SeekBar, TransportControls } from "@/components/player/player-controls";
import { QueueList } from "@/components/player/queue-list";
import { useDisplayedTrack } from "@/components/connect/use-remote";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { artistNames } from "@/lib/player/types";
import { cn } from "@/lib/utils";
import { closeViz, useVizPlayer } from "@/lib/viz-app/player";
import { LightsSwitch } from "../lights-switch";
import { OpenElsewhere } from "../open-elsewhere";
import { VizChip } from "./viz-chip";
import { useVizModule } from "./viz-module";
import { VizAdjust } from "./viz-adjust";
import { stepPreset, useVizKeys, useVizLyrics } from "./viz-controls";
import { VizInfo } from "./viz-info";
import { VizPresetStrip } from "./viz-presets";
import { VizSurface } from "./viz-surface";
import { VizFirstHint, VizStatusLine } from "./viz-view";

const HIDE_AFTER_MS = 3_000;

/** The browser's full screen of the page, as far as this browser has one. */
export function useBrowserFullscreen() {
  const supported = typeof document !== "undefined" && document.fullscreenEnabled === true && typeof document.documentElement.requestFullscreen === "function";
  const [full, setFull] = useState(() => typeof document !== "undefined" && Boolean(document.fullscreenElement));
  useEffect(() => {
    const changed = () => setFull(Boolean(document.fullscreenElement));
    document.addEventListener("fullscreenchange", changed);
    return () => document.removeEventListener("fullscreenchange", changed);
  }, []);
  const enter = useCallback(async () => {
    if (!supported || document.fullscreenElement) return true;
    try {
      await document.documentElement.requestFullscreen({ navigationUI: "hide" });
      useVizPlayer.setState({ needsClick: false });
      return true;
    } catch {
      return false;
    }
  }, [supported]);
  const leave = useCallback(() => {
    if (document.fullscreenElement) void document.exitFullscreen().catch(() => undefined);
  }, []);
  return { supported, full, enter, leave };
}

const dark = "rounded-full bg-black/45 text-white backdrop-blur-sm hover:bg-black/65 hover:text-white";

export function VizImmersive() {
  const { track } = useDisplayedTrack();
  const shown = useVizPlayer((s) => s.shown);
  const moduleViz = useVizModule();
  const stage = useVizPlayer((s) => s.stage);
  const needsClick = useVizPlayer((s) => s.needsClick);
  const from = useVizPlayer((s) => s.from);
  const screen = useBrowserFullscreen();
  const lyrics = useVizLyrics();
  const [panel, setPanel] = useState<"queue" | "info" | null>(null);
  const [strip, setStrip] = useState(false);
  const [menu, setMenu] = useState(false);
  const [elsewhere, setElsewhere] = useState(false);
  const [lights, setLights] = useState(false);
  const [awake, setAwake] = useState(true);
  const controls = useRef<HTMLDivElement>(null);
  const topBar = useRef<HTMLDivElement>(null);
  const bottomBar = useRef<HTMLDivElement>(null);
  // What the controls cover, measured: text and covers of the preset keep out of it while they show.
  const [room, setRoom] = useState({ top: 88, bottom: 200 });
  useEffect(() => {
    if (typeof ResizeObserver === "undefined") return;
    // The gradients' see-through part isn't counted.
    const measure = () => setRoom({ top: Math.max(0, (topBar.current?.offsetHeight ?? 112) - 24), bottom: Math.max(0, (bottomBar.current?.offsetHeight ?? 224) - 24) });
    const observer = new ResizeObserver(measure);
    if (topBar.current) observer.observe(topBar.current);
    if (bottomBar.current) observer.observe(bottomBar.current);
    return () => observer.disconnect();
  }, []);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const entered = useRef(false);

  // Into the browser's full screen when it opens; a page that wasn't clicked gets "Full screen" to click.
  const { supported, enter, leave } = screen;
  useEffect(() => {
    if (!supported || document.fullscreenElement) return;
    void enter().then((ok) => {
      entered.current = ok;
      if (!ok) useVizPlayer.setState({ needsClick: true });
    });
  }, [supported, enter]);
  useEffect(
    () => () => {
      if (entered.current) leave();
      useVizPlayer.setState({ needsClick: false });
    },
    [leave],
  );

  const held = panel !== null || strip || menu || elsewhere || lights;
  const later = useCallback(() => {
    if (timer.current) clearTimeout(timer.current);
    timer.current = setTimeout(() => {
      // Never away while a control has the keyboard's focus.
      const focused = document.activeElement;
      if (focused && controls.current?.contains(focused) && focused.matches(":focus-visible")) return;
      setAwake(false);
    }, HIDE_AFTER_MS);
  }, []);
  const wake = useCallback(() => {
    setAwake(true);
    later();
  }, [later]);
  useEffect(() => {
    later();
    return () => {
      if (timer.current) clearTimeout(timer.current);
    };
  }, [later]);
  const visible = awake || held;

  const toggleFull = useCallback(() => {
    if (document.fullscreenElement) leave();
    else void enter().then((ok) => (entered.current = entered.current || ok));
  }, [enter, leave]);
  useVizKeys("immersive", { onFullscreen: toggleFull, onInfo: () => setPanel((p) => (p === "info" ? null : "info")) });

  const name = moduleViz ? moduleViz.title : stage?.state === "stopped" ? "Lighter picture" : (shown?.name ?? "Starting…");
  const title = track ? `${track.title} · ${artistNames(track)}` : "Nothing plays";
  const iconButton = cn("min-[1920px]:size-12 [&_svg]:min-[1920px]:size-6", dark);

  return (
    <DialogPrimitive.Root open onOpenChange={(open) => !open && closeViz()}>
      <DialogPrimitive.Portal>
        <DialogPrimitive.Content
          className={cn("dark fixed inset-0 z-50 overflow-hidden bg-black text-white outline-none", !visible && "cursor-none")}
          aria-describedby={undefined}
          data-viz-host
          data-testid="viz-immersive"
          onPointerMove={wake}
          onPointerDown={wake}
          onKeyDown={wake}
          onFocus={wake}
          // The layer itself takes the focus: Tab reaches the controls, and no tooltip opens by itself.
          onOpenAutoFocus={(event) => {
            event.preventDefault();
            (event.currentTarget as HTMLElement | null)?.focus();
          }}
          // Escape closes the strip or the side panel first, then immersive.
          onEscapeKeyDown={(event) => {
            if (!strip && panel === null) return;
            event.preventDefault();
            setStrip(false);
            setPanel(null);
          }}
          tabIndex={-1}
        >
          <DialogPrimitive.Title className="sr-only">Visualizer, immersive</DialogPrimitive.Title>
          <p className="sr-only" aria-live="polite">
            {track ? `${track.title} by ${artistNames(track)}. ` : ""}
            {moduleViz ? `${moduleViz.title}, a visualizer of ${moduleViz.moduleName}.` : stage?.state === "stopped" ? "A lighter picture runs." : shown ? `Preset ${shown.name}.` : ""}
          </p>
          <VizSurface place="immersive" className="absolute inset-0" insets={visible ? { top: room.top, right: 0, bottom: room.bottom, left: 0 } : undefined} />

          <div
            ref={controls}
            className={cn("absolute inset-0 flex flex-col justify-between transition-opacity duration-300 motion-reduce:transition-none", visible ? "opacity-100" : "pointer-events-none opacity-0")}
            data-testid="viz-immersive-controls"
            data-visible={visible || undefined}
          >
            {/* Top: leave, what plays, what the picture rests on, full screen. */}
            <div ref={topBar} className="flex items-start gap-3 bg-gradient-to-b from-black/70 to-transparent px-[max(1rem,env(safe-area-inset-left))] pt-[max(1rem,env(safe-area-inset-top))] pr-[max(1rem,env(safe-area-inset-right))] pb-10 min-[1920px]:px-12 min-[1920px]:pt-10">
              <PlayerButton label={from === "view" ? "Leave immersive" : "Close the visualizer"} onClick={() => closeViz()} size="md" className={iconButton} testId="viz-immersive-close">
                <X className="size-5" aria-hidden />
              </PlayerButton>
              <div className="flex min-w-0 flex-1 items-center gap-3">
                {track && <Artwork src={track.artwork_url} size={128} className="hidden size-11 sm:block min-[1920px]:size-20" rounded="rounded-md" />}
                <div className="min-w-0">
                  <p className="truncate font-semibold min-[1920px]:text-3xl" title={title}>
                    {track?.title ?? "Nothing plays"}
                  </p>
                  {track && <p className="truncate text-sm text-white/80 min-[1920px]:text-xl">{artistNames(track)}</p>}
                  {/* Narrow screens: what the picture rests on, under the song (beside it there is no room). */}
                  <span className="mt-1.5 flex sm:hidden">
                    <VizChip dark />
                  </span>
                </div>
              </div>
              <div className="flex shrink-0 items-center gap-1.5">
                <span className="hidden sm:inline-flex">
                  <VizChip dark />
                </span>
                {supported && (needsClick ? (
                  <button type="button" onClick={toggleFull} className="h-9 rounded-full bg-white px-4 text-sm font-medium text-black outline-none focus-visible:ring-2 focus-visible:ring-white focus-visible:ring-offset-2 focus-visible:ring-offset-black" data-testid="viz-needs-click">
                    Full screen
                  </button>
                ) : (
                  <PlayerButton label={screen.full ? "Leave full screen" : "Full screen"} tooltip={screen.full ? "Leave full screen (F)" : "Full screen (F)"} onClick={toggleFull} size="md" className={iconButton} testId="viz-fullscreen">
                    {screen.full ? <Minimize className="size-4" aria-hidden /> : <Maximize className="size-4" aria-hidden />}
                  </PlayerButton>
                ))}
              </div>
            </div>

            <div ref={bottomBar} className="grid gap-3 bg-gradient-to-t from-black/75 via-black/45 to-transparent px-[max(1rem,env(safe-area-inset-left))] pt-12 pr-[max(1rem,env(safe-area-inset-right))] pb-[max(1rem,env(safe-area-inset-bottom))] min-[1920px]:gap-5 min-[1920px]:px-12 min-[1920px]:pb-10">
              <VizStatusLine dark />
              <VizFirstHint dark className="max-w-md" />
              {strip && <VizPresetStrip />}
              <div className="mx-auto grid w-full max-w-3xl gap-2 min-[1920px]:max-w-5xl">
                <SeekBar />
              </div>
              <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-2">
                {/* Presets: previous, the one on screen (opens the strip), next. */}
                <div className="flex min-w-0 items-center gap-1" role="group" aria-label="Preset">
                  <PlayerButton label="Previous preset" tooltip="Previous preset (P)" onClick={() => stepPreset(-1)} size="md" className={iconButton} testId="viz-preset-previous">
                    <ChevronLeft className="size-4" aria-hidden />
                  </PlayerButton>
                  <button
                    type="button"
                    aria-expanded={strip}
                    onClick={() => setStrip((s) => !s)}
                    className={cn("flex h-9 min-w-0 max-w-[11rem] items-center gap-2 px-3 text-sm font-medium outline-none focus-visible:ring-2 focus-visible:ring-white min-[1920px]:h-12 min-[1920px]:max-w-[20rem] min-[1920px]:text-lg", dark)}
                    data-testid="viz-strip-toggle"
                  >
                    <GalleryHorizontal aria-hidden className="size-4 shrink-0" />
                    <span className="truncate">{name}</span>
                    <span className="sr-only">: choose another preset</span>
                  </button>
                  <PlayerButton label="Next preset" tooltip="Next preset (N)" onClick={() => stepPreset(1)} size="md" className={iconButton} testId="viz-preset-next">
                    <ChevronRight className="size-4" aria-hidden />
                  </PlayerButton>
                </div>
                <TransportControls className="order-first w-full sm:order-none sm:w-auto" />
                <div className="flex items-center gap-1">
                  <PlayerButton label="Lyrics" tooltip="Lyrics (L)" pressed={lyrics.on} onClick={lyrics.toggle} size="md" className={iconButton} testId="viz-lyrics-toggle">
                    <MicVocal className="size-4" aria-hidden />
                  </PlayerButton>
                  <PlayerButton label="Queue" pressed={panel === "queue"} onClick={() => setPanel((p) => (p === "queue" ? null : "queue"))} size="md" className={iconButton} testId="viz-queue-toggle">
                    <ListMusic className="size-4" aria-hidden />
                  </PlayerButton>
                  <Popover open={menu} onOpenChange={setMenu}>
                    <PopoverTrigger asChild>
                      <button type="button" aria-label="Adjust the picture" className={cn("grid size-9 place-items-center outline-none focus-visible:ring-2 focus-visible:ring-white min-[1920px]:size-12", dark)} data-testid="viz-look-toggle">
                        <SunMedium className="size-4 min-[1920px]:size-6" aria-hidden />
                      </button>
                    </PopoverTrigger>
                    <PopoverContent side="top" align="end" className="max-h-(--radix-popover-content-available-height) w-72 overflow-y-auto">
                      <VizAdjust />
                    </PopoverContent>
                  </Popover>
                  <OpenElsewhere place="immersive" onOpenChange={setElsewhere} />
                  <LightsSwitch place="immersive" onOpenChange={setLights} />
                  <PlayerButton label="About this picture" tooltip="About this picture (I)" pressed={panel === "info"} onClick={() => setPanel((p) => (p === "info" ? null : "info"))} size="md" className={iconButton} testId="viz-immersive-info">
                    <Info className="size-4" aria-hidden />
                  </PlayerButton>
                </div>
              </div>
            </div>
          </div>

          {panel && (
            <aside
              className="absolute inset-y-0 right-0 z-10 flex w-[min(24rem,100vw)] flex-col border-l border-white/15 bg-black/85 pt-[max(1rem,env(safe-area-inset-top))] pr-[env(safe-area-inset-right)] pb-[env(safe-area-inset-bottom)] backdrop-blur-md min-[1920px]:w-[32rem]"
              aria-label={panel === "queue" ? "Queue" : "About this picture"}
              data-testid={`viz-panel-${panel}`}
            >
              <div className="flex items-center justify-between px-4 pb-2">
                <h2 className="text-sm font-semibold min-[1920px]:text-lg">{panel === "queue" ? "Queue" : "About this picture"}</h2>
                <PlayerButton label={panel === "queue" ? "Close the queue" : "Close the information"} onClick={() => setPanel(null)} size="md" className={dark}>
                  <X className="size-4" aria-hidden />
                </PlayerButton>
              </div>
              <div className="scrollbar-thin min-h-0 flex-1 overflow-y-auto px-4 pb-4">{panel === "queue" ? <QueueList /> : <VizInfo dark />}</div>
            </aside>
          )}
        </DialogPrimitive.Content>
      </DialogPrimitive.Portal>
    </DialogPrimitive.Root>
  );
}
