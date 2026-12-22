"use client";

/**
 * Sonara Visualizer (Phase 44): "Open on another screen", a button for the visualizer's view and immersive mode (U1 leaves
 * them a place: `player/viz-view.tsx`, `player/viz-immersive.tsx`). It opens `/visualizer-display` following this player: on
 * the other monitor where the browser can place windows (Window Management API), else as a new window to move there.
 */
import { MonitorUp } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { cn } from "@/lib/utils";
import { canPlace, displayAddress, openElsewhere, type ElsewhereWindow, type Opened } from "@/lib/viz-app/display/elsewhere";
import { useVizCapabilities, useVizSettings } from "@/lib/viz-app/use-visualizer";
import { useConnectStore } from "@/stores/connect-store";

/** The look of U1's round buttons: in the view (theme colors) and in immersive (dark, over the picture). */
export const ELSEWHERE_BUTTON = {
  view: "grid size-9 shrink-0 place-items-center rounded-full text-muted-foreground outline-none transition-colors hover:bg-accent hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background data-[state=open]:bg-accent data-[state=open]:text-foreground",
  immersive: "grid size-9 shrink-0 place-items-center rounded-full bg-black/45 text-white outline-none backdrop-blur-sm transition-colors hover:bg-black/65 hover:text-white focus-visible:ring-2 focus-visible:ring-white min-[1920px]:size-12",
} as const;

/** `onOpenChange`: whether its popover is open (the immersive view keeps its controls up meanwhile). */
export function OpenElsewhere({ place = "view", className, onOpenChange }: { place?: keyof typeof ELSEWHERE_BUTTON; className?: string; onOpenChange?: (open: boolean) => void }) {
  const settings = useVizSettings();
  const capabilities = useVizCapabilities();
  const deviceId = useConnectStore((s) => s.deviceId);
  const [opened, setOpened] = useState<Opened | null>(null);
  const allowedHere = capabilities.data?.displays;
  const allowedByYou = settings.data?.settings.privacy.displays;
  const win = typeof window === "undefined" ? null : (window as unknown as ElsewhereWindow);
  const placing = win ? canPlace(win) : false;
  const open = async () => setOpened(win ? await openElsewhere(win, displayAddress(deviceId)) : "blocked");
  return (
    <Popover
      onOpenChange={(next) => {
        if (!next) setOpened(null);
        onOpenChange?.(next);
      }}
    >
      <PopoverTrigger asChild>
        <button type="button" aria-label="Open on another screen" className={cn(ELSEWHERE_BUTTON[place], className)} data-testid="viz-open-elsewhere">
          <MonitorUp className={place === "immersive" ? "size-4 min-[1920px]:size-6" : "size-4"} aria-hidden />
        </button>
      </PopoverTrigger>
      <PopoverContent side={place === "immersive" ? "top" : undefined} align="end" className="grid w-[min(20rem,calc(100vw-2rem))] gap-3 text-sm">
        <p className="font-medium">Open on another screen</p>
        {allowedByYou === false ? (
          <p className="text-muted-foreground">
            “Other screens may follow my player” is off.{" "}
            <Link href="/visualizer/displays#who" className="underline underline-offset-4">
              Switch it on
            </Link>
          </p>
        ) : allowedHere === false ? (
          <p className="text-muted-foreground">This server doesn’t allow displays now. An administrator can switch them on.</p>
        ) : (
          <>
            <p className="text-muted-foreground">
              {placing
                ? "The picture opens on your other screen and follows this player. Choose Full screen there."
                : "The picture opens in a new window that follows this player: move it to the other screen and choose Full screen there."}
            </p>
            <Button onClick={() => void open()} disabled={!settings.data || !capabilities.data}>
              Open
            </Button>
            {opened === "blocked" && (
              <p role="alert" className="text-destructive">
                The browser didn’t open the window. Allow pop-ups for Sonara, or open {displayAddress(null)} on the other screen.
              </p>
            )}
            {opened === "placed" && <p className="text-muted-foreground">It’s open on the other screen.</p>}
            <p className="text-xs text-muted-foreground">
              On a television or another device, open {displayAddress(null)} there and sign in.{" "}
              <Link href="/visualizer/displays" className="underline underline-offset-4">
                Displays and overlays
              </Link>
            </p>
          </>
        )}
      </PopoverContent>
    </Popover>
  );
}
