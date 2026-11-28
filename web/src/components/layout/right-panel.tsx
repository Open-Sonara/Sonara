"use client";

import { X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { LyricsPanel } from "@/components/player/lyrics-panel";
import { NowPlayingPanel } from "@/components/player/now-playing-panel";
import { QueueList } from "@/components/player/queue-list";
import { useMediaQuery } from "@/lib/utils/use-media-query";
import { useUiStore, type RightPanelTab } from "@/stores/ui-store";

function PanelTabs() {
  const tab = useUiStore((s) => s.rightPanelTab);
  const openRightPanel = useUiStore((s) => s.openRightPanel);
  return (
    <Tabs value={tab} onValueChange={(value) => openRightPanel(value as RightPanelTab)} className="min-h-0 flex-1 gap-4">
      <TabsList className="w-full">
        <TabsTrigger value="now-playing">Now playing</TabsTrigger>
        <TabsTrigger value="lyrics">Lyrics</TabsTrigger>
        <TabsTrigger value="queue">Queue</TabsTrigger>
      </TabsList>
      <TabsContent value="lyrics" className="scrollbar-thin min-h-0 overflow-y-auto">
        <LyricsPanel />
      </TabsContent>
      <TabsContent value="now-playing" className="scrollbar-thin min-h-0 overflow-y-auto">
        <NowPlayingPanel />
      </TabsContent>
      <TabsContent value="queue" className="scrollbar-thin min-h-0 overflow-y-auto">
        <QueueList />
      </TabsContent>
    </Tabs>
  );
}

/**
 * Collapsible right panel (now playing / queue). Inline on wide screens,
 * a sheet on medium screens. Phones use the full-screen player instead.
 */
export function RightPanel() {
  const open = useUiStore((s) => s.rightPanelOpen);
  const close = useUiStore((s) => s.closeRightPanel);
  const isWide = useMediaQuery("(min-width: 1024px)");
  const isPhone = useMediaQuery("(max-width: 767px)");

  if (isWide) {
    if (!open) return null;
    return (
      <aside
        aria-label="Now playing, lyrics and queue"
        className="flex w-80 shrink-0 flex-col gap-3 border-l border-sidebar-border bg-sidebar p-4 animate-fade-in xl:w-96"
      >
        <div className="flex items-center justify-between">
          <h2 className="text-sm font-semibold">Playback</h2>
          <Button variant="ghost" size="icon-sm" aria-label="Close panel" onClick={close}>
            <X aria-hidden />
          </Button>
        </div>
        <PanelTabs />
      </aside>
    );
  }

  return (
    <Sheet open={open && !isPhone} onOpenChange={(next) => !next && close()}>
      <SheetContent side="right" className="w-full gap-3 p-4 sm:max-w-sm">
        <SheetHeader className="p-0">
          <SheetTitle>Playback</SheetTitle>
          <SheetDescription className="sr-only">Now playing and the playback queue</SheetDescription>
        </SheetHeader>
        <PanelTabs />
      </SheetContent>
    </Sheet>
  );
}
