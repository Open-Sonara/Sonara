"use client";

/**
 * Sonara Visualizer (Phase 44): importing a timeline file (`*.sonara-timeline.json`). The file is read and checked here
 * with the engine's own reader before it's sent; the server checks it again and looks for the recording it was made for:
 * the same file, the same ISRC or MusicBrainz id, or the same title, artist and length. Never another version of the song.
 */
import { useQueryClient } from "@tanstack/react-query";
import { useRouter } from "next/navigation";
import { useId, useRef, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { errorMessage } from "@/lib/api/errors";
import { type TimelineImported, timelinesApi } from "@/lib/viz-app/timelines/api";
import { loadTimelineEngine } from "@/lib/viz-app/timelines/engine";
import { rememberSaved } from "@/lib/viz-app/timelines/use-timelines";
import { timelineHref } from "@/lib/viz-app/timelines/links";
import { songLine, SongPickerDialog } from "./parts";

/** A file larger than this isn't a timeline (the document is at most 256 KB, plus the recording and names). */
const MAX_FILE_BYTES = 512 * 1024;

/** Reads a picked file and checks it as the engine would; a sentence for people when it can't be a timeline. */
export async function readTimelineFile(file: Blob): Promise<{ document: unknown } | { error: string }> {
  if (file.size > MAX_FILE_BYTES) return { error: "This file is too large to be a timeline." };
  let data: unknown;
  try {
    data = JSON.parse(await file.text());
  } catch {
    return { error: "This file isn’t a Sonara timeline: it isn’t even JSON." };
  }
  const engine = await loadTimelineEngine();
  const checked = engine.normalizeTimeline(data);
  if ("error" in checked && checked.error) return { error: checked.error.message };
  return { document: data };
}

export function ImportTimelineDialog({ open, onOpenChange }: { open: boolean; onOpenChange: (open: boolean) => void }) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const input = useRef<HTMLInputElement>(null);
  const id = useId();
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const [done, setDone] = useState<TimelineImported | null>(null);
  const [linking, setLinking] = useState(false);

  const reset = () => {
    setProblem(null);
    setDone(null);
    setBusy(false);
    if (input.current) input.current.value = "";
  };
  const close = () => {
    reset();
    onOpenChange(false);
  };
  const open_ = (imported: TimelineImported) => {
    close();
    router.push(timelineHref(imported.timeline.id));
  };

  const pick = async (file: File | undefined) => {
    if (!file) return;
    setBusy(true);
    setProblem(null);
    try {
      const read = await readTimelineFile(file);
      if ("error" in read) {
        setProblem(read.error);
        return;
      }
      const imported = await timelinesApi.import(read.document);
      rememberSaved(queryClient, imported.timeline);
      setDone(imported);
    } catch (error) {
      setProblem(errorMessage(error, "Couldn’t import the file."));
    } finally {
      setBusy(false);
    }
  };

  const link = async (trackId: string) => {
    if (!done) return;
    setBusy(true);
    try {
      const saved = await timelinesApi.update(done.timeline.id, { version: done.timeline.version, track_id: trackId });
      rememberSaved(queryClient, saved.timeline);
      setLinking(false);
      toast.success(`“${saved.timeline.name}” is for ${songLine(saved.timeline.track, saved.timeline.recording)} now.`);
      open_({ ...done, timeline: saved.timeline });
    } catch (error) {
      toast.error(errorMessage(error, "Couldn’t link the timeline to that song."));
      setBusy(false);
    }
  };

  const match = done?.match;
  const linkedTo = done?.timeline.track;
  return (
    <>
      <Dialog open={open && !linking} onOpenChange={(next) => (next ? onOpenChange(true) : !busy && close())}>
        <DialogContent className="sm:max-w-lg" data-testid="viz-timeline-import-dialog">
          <DialogHeader>
            <DialogTitle>Import a timeline</DialogTitle>
            <DialogDescription>A file somebody downloaded from Sonara. It holds no sound: it plays with the same recording of the song in your library.</DialogDescription>
          </DialogHeader>
          {!done ? (
            <div className="grid gap-2">
              <label htmlFor={id} className="text-sm font-medium">
                Timeline file
              </label>
              <input
                ref={input}
                id={id}
                type="file"
                accept=".json,application/json"
                disabled={busy}
                onChange={(e) => void pick(e.target.files?.[0])}
                className="block w-full text-sm file:mr-3 file:h-8 file:rounded-lg file:border file:border-border file:bg-background file:px-2.5 file:text-sm file:font-medium hover:file:bg-muted"
                data-testid="viz-timeline-file"
              />
              {busy && <p className="text-sm text-muted-foreground" role="status">Reading the file…</p>}
              {problem && (
                <p className="text-sm text-destructive" role="alert">
                  {problem}
                </p>
              )}
            </div>
          ) : (
            <div className="grid gap-2 text-sm" role="status" data-testid="viz-timeline-imported">
              <p className="font-medium">“{done.timeline.name}” is yours now.</p>
              {match?.state === "linked" && linkedTo && <p>It plays with {songLine(linkedTo)}: the same recording it was made for.</p>}
              {match?.state === "check" && linkedTo && (
                <p>It’s probably for {songLine(linkedTo)}. Look at the timing in the editor: until you say it fits, it doesn’t play by itself.</p>
              )}
              {match?.state === "none" && <p>No song here is the recording it was made for. Choose the song it is for; another version of a song has other times.</p>}
              {done.notes.length > 0 && (
                <ul className="grid list-disc gap-1 pl-5 text-muted-foreground">
                  {done.notes.map((n, i) => (
                    <li key={`${n.code}:${i}`}>{n.message}</li>
                  ))}
                </ul>
              )}
            </div>
          )}
          <DialogFooter>
            {!done ? (
              <Button variant="outline" onClick={close} disabled={busy}>
                Cancel
              </Button>
            ) : (
              <>
                {match?.state !== "linked" && (
                  <Button variant="outline" onClick={() => setLinking(true)} disabled={busy} data-testid="viz-timeline-choose-song">
                    Choose the song
                  </Button>
                )}
                <Button onClick={() => open_(done)} disabled={busy} data-testid="viz-timeline-open-imported">
                  Open it
                </Button>
              </>
            )}
          </DialogFooter>
        </DialogContent>
      </Dialog>
      <SongPickerDialog
        open={linking}
        onOpenChange={setLinking}
        title="Which song is it for?"
        description={`It was made for ${songLine(null, done?.timeline.recording)}${done?.timeline.recording.duration_ms ? ` (${Math.round(done.timeline.recording.duration_ms / 1000)} seconds)` : ""}.`}
        confirm="Link to this song"
        candidates={match?.candidates ?? []}
        busy={busy}
        onChoose={(song) => void link(song.id)}
      />
    </>
  );
}
