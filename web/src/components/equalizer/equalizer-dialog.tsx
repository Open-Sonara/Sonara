"use client";

import { useState } from "react";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { selectCurrentEntry, usePlayerStore } from "@/stores/player-store";
import { useEqDialogStore, type EqDialogSong } from "@/stores/eq-dialog-store";
import { DefaultEqEditor, SongEqEditor } from "./equalizer-editors";

/**
 * The equalizer as a dialog (mounted once in the app shell): the default EQ, and the song's own EQ for the song it
 * was opened for (a song's menu) or the one playing.
 */
export function EqualizerDialog() {
  const open = useEqDialogStore((s) => s.open);
  const asked = useEqDialogStore((s) => s.song);
  if (!open) return null;
  return <EqualizerDialogContent key={asked?.trackId ?? "playing"} asked={asked} />;
}

function EqualizerDialogContent({ asked }: { asked: EqDialogSong | null }) {
  const close = useEqDialogStore((s) => s.close);
  const playing = usePlayerStore(selectCurrentEntry);
  const [tab, setTab] = useState(asked ? "song" : "default");
  const song = asked ?? (playing ? { trackId: playing.track.id, title: playing.track.title } : null);
  return (
    <Dialog open onOpenChange={(next) => !next && close()}>
      <DialogContent className="max-h-[calc(100dvh-2rem)] overflow-y-auto overscroll-contain sm:max-w-3xl" data-testid="eq-dialog">
        <DialogHeader>
          <DialogTitle>Equalizer</DialogTitle>
          <DialogDescription>{song ? "Your default EQ plays for every song; a song can have its own EQ, used on top of the default or instead of it." : "Your default EQ plays for every song."}</DialogDescription>
        </DialogHeader>
        {song ? (
          <Tabs value={tab} onValueChange={setTab} className="min-w-0">
            <TabsList aria-label="Which equalizer" className="max-w-full">
              <TabsTrigger value="default">Default EQ</TabsTrigger>
              <TabsTrigger value="song">This song</TabsTrigger>
            </TabsList>
            <TabsContent value="default" className="pt-2">
              <DefaultEqEditor />
            </TabsContent>
            <TabsContent value="song" className="grid min-w-0 gap-3 pt-2">
              <h3 className="truncate text-sm font-semibold" title={song.title}>
                {song.title}
              </h3>
              <SongEqEditor key={song.trackId} trackId={song.trackId} title={song.title} />
            </TabsContent>
          </Tabs>
        ) : (
          <DefaultEqEditor />
        )}
      </DialogContent>
    </Dialog>
  );
}
