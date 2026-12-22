"use client";

/**
 * Sonara Visualizer (Phase 44): the picture in the full-screen player, in place of the artwork. Under it: what it rests on,
 * the preset (a menu to choose another), immersive and ambient, and "About this picture". The queue and the lyrics stay
 * beside it as they are beside the artwork.
 */
import { Camera, ChevronDown, Info, Maximize, MoonStar, SunMedium } from "lucide-react";
import Link from "next/link";
import { useEffect, useState, useSyncExternalStore } from "react";
import { Button } from "@/components/ui/button";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { PlayerButton } from "@/components/player/player-controls";
import { useReducedMotion } from "@/lib/timemachine/motion";
import { cn } from "@/lib/utils";
import { openVizCapture } from "@/lib/viz-app/capture/open";
import { VIZ_SETTINGS, vizBuilt } from "@/lib/viz-app/nav";
import { leaveVizForPage, openViz, useVizPlayer, vizCaptureSource } from "@/lib/viz-app/player";
import { LightsSwitch } from "../lights-switch";
import { OpenElsewhere } from "../open-elsewhere";
import { VizAdjust } from "./viz-adjust";
import { retryShown, VizChip } from "./viz-chip";
import { useVizKeys } from "./viz-controls";
import { VizInfo } from "./viz-info";
import { VizPresetList } from "./viz-presets";
import { VizSurface } from "./viz-surface";
import { useVizModule } from "./viz-module";

const HINT_KEY = "sonara.visualizer.hinted";

function readHinted(): boolean {
  try {
    return localStorage.getItem(HINT_KEY) === "1";
  } catch {
    return true;
  }
}

const hintListeners = new Set<() => void>();
function subscribeHint(listener: () => void) {
  hintListeners.add(listener);
  return () => hintListeners.delete(listener);
}

export function dismissVizHint(): void {
  try {
    localStorage.setItem(HINT_KEY, "1");
  } catch {
    // Then it shows again next time.
  }
  for (const listener of hintListeners) listener();
}

/** The first time on this device: what the picture does, and that reduced motion was found. */
export function VizFirstHint({ dark = false, className }: { dark?: boolean; className?: string }) {
  const hinted = useSyncExternalStore(subscribeHint, readHinted, () => true);
  const reduced = useReducedMotion();
  if (hinted) return null;
  return (
    <section
      aria-label="About the visualizer"
      className={cn("grid gap-2 rounded-xl border p-2.5 text-sm", dark ? "border-white/20 bg-black/75 text-white" : "border-border bg-card", className)}
      data-testid="viz-hint"
    >
      <p>
        The picture follows the music and never changes it: when it can’t keep up, it gets simpler and the music plays on.
        {reduced && " Your device asks for reduced motion, so pictures move slowly and don’t flash."}
      </p>
      <div className="flex flex-wrap items-center gap-2">
        <Button size="sm" variant={dark ? "secondary" : "outline"} onClick={dismissVizHint}>
          Got it
        </Button>
        {vizBuilt("settings") && (
          <Link
            href={VIZ_SETTINGS}
            onClick={() => {
              dismissVizHint();
              leaveVizForPage();
            }}
            className={cn("rounded-sm text-sm underline-offset-4 outline-none hover:underline focus-visible:ring-2", dark ? "text-white focus-visible:ring-white" : "text-brand-text focus-visible:ring-ring")}>
            Settings
          </Link>
        )}
      </div>
    </section>
  );
}

/** One sentence when something about the picture changed that somebody should know, and "Try again" for a stopped preset. */
export function VizStatusLine({ dark = false, className }: { dark?: boolean; className?: string }) {
  const notice = useVizPlayer((s) => s.notice);
  const stage = useVizPlayer((s) => s.stage);
  const failed = useVizPlayer((s) => s.failed);
  const stopped = stage?.state === "stopped";
  const sentence = failed ?? (stopped ? (stage.reason ?? "This preset stopped. A lighter picture runs instead.") : notice);
  return (
    <div role="status" aria-live="polite" className={cn("min-h-0", className)}>
      {sentence && (
        <p className={cn("flex flex-wrap items-center gap-x-3 gap-y-1 text-sm", dark ? "text-white/90" : "text-muted-foreground")} data-testid="viz-status-line">
          <span>{sentence}</span>
          {stopped && !failed && (
            <Button size="sm" variant={dark ? "secondary" : "outline"} onClick={() => void retryShown()}>
              Try again
            </Button>
          )}
        </p>
      )}
    </div>
  );
}

const ICON_BUTTON =
  "grid size-9 shrink-0 place-items-center rounded-full text-muted-foreground outline-none transition-colors hover:bg-accent hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background data-[state=open]:bg-accent data-[state=open]:text-foreground";

export function VizView({ className }: { className?: string }) {
  const shown = useVizPlayer((s) => s.shown);
  const stage = useVizPlayer((s) => s.stage);
  const [presetsOpen, setPresetsOpen] = useState(false);
  const [infoOpen, setInfoOpen] = useState(false);
  useVizKeys("view");
  // Back from immersive or ambient: the keyboard's focus goes to the button that opened it (after the dialog's own).
  useEffect(() => {
    const back = useVizPlayer.getState().back;
    if (!back) return;
    useVizPlayer.setState({ back: null });
    const frame = requestAnimationFrame(() => document.querySelector<HTMLElement>(`[data-testid="viz-open-${back}"]`)?.focus());
    return () => cancelAnimationFrame(frame);
  }, []);
  const moduleViz = useVizModule();
  const name = moduleViz ? moduleViz.title : stage?.state === "stopped" ? "Lighter picture" : (shown?.name ?? "Starting…");
  return (
    <div className="mx-auto grid w-full max-w-[min(26rem,62vh)] gap-2" data-testid="viz-view">
      <div className={cn("relative", className)}>
        <VizSurface place="view" className="size-full rounded-2xl" insets={{ top: 40, right: 0, bottom: 0, left: 0 }} />
        <div className="absolute inset-x-2 top-2 flex min-w-0 items-start gap-2">
          <VizChip dark />
          {/* A module's frame draws in its own sandbox: nothing of it can be saved from here. */}
          {vizBuilt("capture") && !moduleViz && (
            <button
              type="button"
              aria-label="Save a picture or clip"
              className="ml-auto grid size-7 shrink-0 place-items-center rounded-full bg-black/55 text-white outline-none backdrop-blur-sm transition-colors hover:bg-black/70 focus-visible:ring-2 focus-visible:ring-ring"
              onClick={() => openVizCapture(vizCaptureSource, "picture")}
              data-testid="viz-capture-open"
            >
              <Camera className="size-3.5" aria-hidden />
            </button>
          )}
        </div>
        <VizFirstHint dark className="absolute inset-x-2 bottom-2" />
      </div>
      <div className="flex min-w-0 items-center gap-1">
        <Popover open={presetsOpen} onOpenChange={setPresetsOpen}>
          <PopoverTrigger asChild>
            <Button variant="ghost" className="min-w-0 justify-start gap-1.5 px-2" aria-label={moduleViz ? `Module visualizer: ${name}. Choose a preset` : `Preset: ${name}. Choose another`} data-testid="viz-preset-menu">
              <span className="truncate font-medium">{name}</span>
              <ChevronDown aria-hidden className="size-4 shrink-0 text-muted-foreground" />
            </Button>
          </PopoverTrigger>
          <PopoverContent align="start" className="w-[min(22rem,calc(100vw-2rem))]">
            <VizPresetList onPicked={() => setPresetsOpen(false)} />
          </PopoverContent>
        </Popover>
        <div className="ml-auto flex shrink-0 items-center gap-1">
          <Popover>
            <PopoverTrigger asChild>
              <button type="button" aria-label="Adjust the picture" className={ICON_BUTTON} data-testid="viz-adjust-toggle">
                <SunMedium className="size-4" aria-hidden />
              </button>
            </PopoverTrigger>
            {/* Upward, over the picture and lower than its own buttons at the top, so it never half-covers the song's buttons
                under the toolbar (a phone has little room below); longer lists scroll. */}
            <PopoverContent side="top" align="end" className="max-h-[min(var(--radix-popover-content-available-height),15rem)] w-72 overflow-y-auto">
              <VizAdjust />
            </PopoverContent>
          </Popover>
          <OpenElsewhere place="view" />
          <LightsSwitch place="view" />
          <Popover open={infoOpen} onOpenChange={setInfoOpen}>
            <PopoverTrigger asChild>
              <button type="button" aria-label="About this picture" className={ICON_BUTTON} data-testid="viz-info-toggle">
                <Info className="size-4" aria-hidden />
              </button>
            </PopoverTrigger>
            <PopoverContent align="end" className="max-h-(--radix-popover-content-available-height) w-[min(22rem,calc(100vw-2rem))] overflow-y-auto">
              <VizInfo active={infoOpen} />
            </PopoverContent>
          </Popover>
          <PlayerButton label="Ambient" tooltip="Ambient: calm and dim, for a screen in the background" onClick={() => openViz("ambient")} size="md" testId="viz-open-ambient">
            <MoonStar className="size-4" aria-hidden />
          </PlayerButton>
          <PlayerButton label="Immersive" tooltip="Immersive: the picture on the whole screen" onClick={() => openViz("immersive")} size="md" testId="viz-open-immersive">
            <Maximize className="size-4" aria-hidden />
          </PlayerButton>
        </div>
      </div>
      <VizStatusLine />
    </div>
  );
}
