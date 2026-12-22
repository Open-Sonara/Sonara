"use client";

/**
 * Sonara Visualizer (Phase 44): "Lights", a button for the visualizer's view and immersive mode (U1 leaves them a place:
 * `player/viz-view.tsx`, `player/viz-immersive.tsx`): lamps on or off with this player's music, what they show, how bright
 * at most, quiet, and what they do now. Only there when this server has lights open to you (`capabilities.lights`).
 */
import { Lightbulb } from "lucide-react";
import Link from "next/link";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { ErrorState } from "@/components/ui/states";
import { cn } from "@/lib/utils";
import { useLights } from "@/lib/viz-app/lights/use-lights";
import { lightsAbsent } from "@/lib/viz-app/lights/words";
import { useVizCapabilities } from "@/lib/viz-app/use-visualizer";
import { useConnectStore } from "@/stores/connect-store";
import { LightsMapping, LightsPower } from "./lights/lights-controls";
import { ELSEWHERE_BUTTON } from "./open-elsewhere";

/** `onOpenChange`: whether its popover is open (the immersive view keeps its controls up meanwhile). */
export function LightsSwitch({ place = "view", className, onOpenChange }: { place?: keyof typeof ELSEWHERE_BUTTON; className?: string; onOpenChange?: (open: boolean) => void }) {
  const capabilities = useVizCapabilities();
  const deviceId = useConnectStore((s) => s.deviceId);
  const offered = capabilities.data?.lights === true;
  const lights = useLights(offered);
  if (!offered) return null;
  const on = lights.data?.session != null;
  return (
    <Popover onOpenChange={onOpenChange}>
      <PopoverTrigger asChild>
        <button type="button" aria-label={on ? "Lights: on" : "Lights"} className={cn(ELSEWHERE_BUTTON[place], on && (place === "view" ? "text-brand" : "text-amber-200"), className)} data-testid="viz-lights">
          <Lightbulb className={place === "immersive" ? "size-4 min-[1920px]:size-6" : "size-4"} aria-hidden />
        </button>
      </PopoverTrigger>
      <PopoverContent side={place === "immersive" ? "top" : undefined} align="end" className="grid max-h-(--radix-popover-content-available-height) w-[min(22rem,calc(100vw-2rem))] gap-4 overflow-y-auto text-sm">
        {!lights.data ? (
          lights.isError ? (
            <ErrorState error={lights.error} title="Couldn’t load the lights" onRetry={() => void lights.refetch()} />
          ) : (
            <p role="status" className="text-muted-foreground">
              Loading the lights…
            </p>
          )
        ) : (
          <>
            <LightsPower answer={lights.data} deviceId={deviceId} compact />
            {!lightsAbsent(lights.data) && <LightsMapping answer={lights.data} compact />}
            <Link href="/visualizer/lights" className="text-sm underline underline-offset-4">
              More on the Lights page
            </Link>
          </>
        )}
      </PopoverContent>
    </Popover>
  );
}
