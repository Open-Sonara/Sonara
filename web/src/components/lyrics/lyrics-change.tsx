"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ChevronLeft, ChevronRight, Hand, Play, RefreshCw, RotateCcw, ScrollText } from "lucide-react";
import { usePathname, useRouter } from "next/navigation";
import { useEffect, useMemo, useRef, useState } from "react";
import { toast } from "sonner";
import { useDisplayedTrack, useRemoteDevice, useRemotePosition } from "@/components/connect/use-remote";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Skeleton } from "@/components/ui/skeleton";
import { tracksApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { Lyrics, LyricsCandidate, LyricsCandidates } from "@/lib/api/types";
import { useDeviceWords } from "@/lib/desktop/use-device-words";
import { sourceHere } from "@/lib/library/play-source";
import { TRANSCODING_REQUIRED_MESSAGE, isPlayable, toPlayerTrack } from "@/lib/library/track-mapping";
import {
  KIND_LABELS,
  candidateLyrics,
  candidateSource,
  firstLines,
  formatMs,
  keepNote,
  lengthNote,
  previewOffsetLabel,
  previewShortcut,
  replaceNote,
  retimedNote,
  tapOffset,
  tapTarget,
} from "@/lib/lyrics/preview";
import { isTypingTarget } from "@/lib/player/shortcuts";
import { readPosition } from "@/lib/player/position";
import { cn } from "@/lib/utils";
import { useLyricsChangeStore, type LyricsChangeTarget, type LyricsPreview } from "@/stores/lyrics-change-store";
import { selectCurrentEntry, usePlayerStore } from "@/stores/player-store";
import { useUiStore } from "@/stores/ui-store";
import { LyricsSyncEditor } from "./lyrics-sync-editor";

const NUDGES = [-1000, -100, -10, 10, 100, 1000] as const;

/** The preview of another candidate for this track, as lyrics the usual renderers show (null when there's none). */
export function useLyricsPreview(trackId: string | null | undefined): { preview: LyricsPreview; lyrics: Lyrics } | null {
  const preview = useLyricsChangeStore((s) => s.preview);
  const lyrics = useMemo(() => (preview ? candidateLyrics(preview.candidate, preview.trackId, preview.offsetMs) : null), [preview]);
  if (!preview || !lyrics || !trackId || preview.trackId !== trackId) return null;
  return { preview, lyrics };
}

/** "Change lyrics": opens the list of lyrics this track could use. */
export function ChangeLyricsButton({ target, hasLyrics, iconOnly = false, className }: { target: LyricsChangeTarget; hasLyrics: boolean; iconOnly?: boolean; className?: string }) {
  const open = useLyricsChangeStore((s) => s.openChooser);
  const label = hasLyrics ? "Change lyrics" : "Choose lyrics";
  if (iconOnly) {
    return (
      <Button variant="ghost" size="icon" aria-label={label} title={label} className={className} onClick={() => open(target)} data-testid="lyrics-change-open">
        <ScrollText aria-hidden />
      </Button>
    );
  }
  return (
    <Button size="sm" variant="ghost" className={className} onClick={() => open(target)} data-testid="lyrics-change-open">
      <ScrollText aria-hidden /> {label}
    </Button>
  );
}

/** The playback position (ms) of the song shown: this browser's, or the device being controlled. */
function usePositionReader(): () => number {
  const remote = useRemoteDevice();
  const remotePosition = useRemotePosition();
  return () => (remote ? remotePosition : (readPosition() ?? usePlayerStore.getState().currentTime)) * 1000;
}

/**
 * The preview controls, above the candidate's lyrics in the side panel and the full lyrics view: what's being
 * previewed, the timing (nudges, reset, tap to set the offset) and the way out (use, sync it yourself, cancel).
 */
export function LyricsPreviewBar({ preview, className }: { preview: LyricsPreview; className?: string }) {
  const { nudge, setOffset, setTapLine, setStep, endPreview, openChooser } = useLyricsChangeStore.getState();
  const remote = useRemoteDevice();
  const words = useDeviceWords();
  const position = usePositionReader();
  const localTime = usePlayerStore((s) => s.currentTime);
  const remotePosition = useRemotePosition();
  const currentMs = (remote ? remotePosition : localTime) * 1000;
  const trackMs = useQueryClient().getQueryData<LyricsCandidates>(queryKeys.lyricsCandidates(preview.trackId))?.duration_ms ?? null;
  const { candidate, offsetMs } = preview;
  const lines = candidate.lines;
  const target = candidate.synced ? tapTarget(lines, currentMs, offsetMs, preview.tapLine) : null;
  const length = lengthNote(candidate, trackMs);
  const tap = () => {
    if (target === null) return;
    setOffset(tapOffset(lines[target].time_ms, position()));
    setTapLine(null);
  };
  return (
    <section
      aria-label="Lyrics preview"
      className={cn("sticky top-0 z-10 grid gap-2 rounded-xl border bg-card p-3 text-card-foreground shadow-sm", className)}
      data-testid="lyrics-preview"
      data-candidate={candidate.id}
    >
      <div className="flex flex-wrap items-center gap-1.5">
        <Badge>Preview</Badge>
        <span className="text-sm font-medium">{candidateSource(candidate)}</span>
        <Badge variant="outline">{KIND_LABELS[candidate.kind]}</Badge>
        {length && <span className="text-xs text-muted-foreground">{length}</span>}
      </div>
      <p className="text-xs text-muted-foreground">
        {candidate.synced ? "These lyrics follow the song as it plays. " : ""}The song’s lyrics don’t change until you choose to use these.
      </p>
      {retimedNote(candidate) && <p className="text-xs text-muted-foreground">{retimedNote(candidate)}</p>}
      {candidate.link && <LrcredCredit link={candidate.link} />}
      {candidate.synced && target !== null && (
        <>
          <div className="flex flex-wrap items-center gap-1" role="group" aria-label="Timing">
            {NUDGES.slice(0, 3).map((d) => (
              <Button key={d} size="sm" variant="outline" className="px-2 tabular-nums" aria-label={`Show lines ${formatMs(d)} earlier`} onClick={() => nudge(d)}>
                −{formatMs(d)}
              </Button>
            ))}
            <span className="min-w-28 text-center text-xs font-medium tabular-nums" aria-live="polite" data-testid="lyrics-preview-offset">
              {previewOffsetLabel(offsetMs)}
            </span>
            {NUDGES.slice(3).map((d) => (
              <Button key={d} size="sm" variant="outline" className="px-2 tabular-nums" aria-label={`Show lines ${formatMs(d)} later`} onClick={() => nudge(d)}>
                +{formatMs(d)}
              </Button>
            ))}
            <Button size="sm" variant="ghost" onClick={() => setOffset(0)} disabled={offsetMs === 0}>
              <RotateCcw aria-hidden /> Reset
            </Button>
          </div>
          <div className="grid min-w-0 gap-1" role="group" aria-label="Tap to set the offset">
            <span className="text-xs text-muted-foreground">Or tap as this line starts, and the offset follows:</span>
            <div className="flex min-w-0 items-center gap-1">
              <Button size="icon-sm" variant="ghost" aria-label="The line before" disabled={target <= 0} onClick={() => setTapLine(target - 1)}>
                <ChevronLeft aria-hidden />
              </Button>
              <span className="min-w-0 flex-1 truncate text-sm" data-testid="lyrics-preview-tap-line">
                {lines[target].text || "♪"}
              </span>
              <Button size="icon-sm" variant="ghost" aria-label="The line after" disabled={target >= lines.length - 1} onClick={() => setTapLine(target + 1)}>
                <ChevronRight aria-hidden />
              </Button>
              <Button size="sm" variant="secondary" onClick={tap} data-testid="lyrics-preview-tap">
                <Hand aria-hidden /> Tap
              </Button>
            </div>
          </div>
          <p className="hidden text-xs text-muted-foreground sm:block">
            Keys: <kbd className="rounded border px-1">[</kbd> and <kbd className="rounded border px-1">]</kbd> move the lines 0.1 s (with Shift 1 s, with Alt 10 ms),{" "}
            <kbd className="rounded border px-1">T</kbd> taps, <kbd className="rounded border px-1">0</kbd> resets.
          </p>
        </>
      )}
      <div className="flex flex-wrap gap-2">
        <Button size="sm" onClick={() => setStep("confirm")} data-testid="lyrics-preview-use">
          {candidate.instrumental ? "Mark as instrumental" : candidate.synced ? "Use these lyrics" : "Use as plain lyrics"}
        </Button>
        {!candidate.instrumental && (
          <Button size="sm" variant="outline" onClick={() => setStep("sync")} disabled={Boolean(remote)} title={remote ? `Play the song ${words.on} to sync it` : undefined}>
            Sync it yourself
          </Button>
        )}
        <Button size="sm" variant="outline" onClick={() => openChooser({ trackId: preview.trackId, title: preview.title })}>
          Other lyrics
        </Button>
        <Button size="sm" variant="ghost" onClick={endPreview} data-testid="lyrics-preview-cancel">
          Cancel
        </Button>
      </div>
    </section>
  );
}

/** lrc.red's terms: credit it and link back wherever its lyrics are shown. */
function LrcredCredit({ link }: { link: string }) {
  return (
    <p className="text-xs text-muted-foreground">
      Lyrics from{" "}
      <a href={link} target="_blank" rel="noreferrer noopener" className="underline underline-offset-2">
        lrc.red
      </a>
      .
    </p>
  );
}

function CandidateCard({ candidate, trackMs, onPick }: { candidate: LyricsCandidate; trackMs: number | null; onPick: () => void }) {
  const length = lengthNote(candidate, trackMs);
  const preview = firstLines(candidate);
  const retimed = retimedNote(candidate);
  return (
    <li className="grid gap-1">
      <button
        type="button"
        onClick={onPick}
        className="grid w-full gap-1 rounded-xl border p-3 text-left outline-none transition-colors hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring"
        data-testid="lyrics-candidate"
        data-candidate={candidate.id}
      >
        <span className="flex flex-wrap items-center gap-1.5">
          <span className="text-sm font-medium">{candidateSource(candidate)}</span>
          <Badge variant="outline">{KIND_LABELS[candidate.kind]}</Badge>
          {candidate.signature && <Badge variant="secondary">Exact match</Badge>}
          {length && <span className={cn("text-xs", candidate.duration_match === false ? "text-warning" : "text-muted-foreground")}>{length}</span>}
        </span>
        {candidate.title && (
          <span className="truncate text-xs text-muted-foreground">
            {[candidate.title, candidate.artist, candidate.album].filter(Boolean).join(" · ")}
          </span>
        )}
        <span className="line-clamp-2 text-sm text-muted-foreground">{preview.length ? preview.join(" / ") : candidate.instrumental ? "No lyrics: the song is instrumental." : "—"}</span>
        {retimed && <span className="text-xs text-muted-foreground">{retimed}</span>}
      </button>
      {candidate.link && <LrcredCredit link={candidate.link} />}
    </li>
  );
}

const LRCLIB_NOTES: Record<string, string> = {
  disabled: "Online lookups (LRCLIB) are turned off in Settings → Lyrics, so only the file’s lyrics and the stored ones are listed.",
  not_searched: "LRCLIB wasn’t asked: the track has no title or artist.",
};

/** Plays a track now (right after the current one, keeping the queue). */
async function playNow(trackId: string): Promise<boolean> {
  const track = await tracksApi.get(trackId);
  if (!isPlayable(track)) {
    toast.error(TRANSCODING_REQUIRED_MESSAGE);
    return false;
  }
  const store = usePlayerStore.getState();
  const hadQueue = store.queue.length > 0;
  store.playNext(toPlayerTrack(track), sourceHere(null));
  if (hadQueue) usePlayerStore.getState().jumpTo(usePlayerStore.getState().index + 1);
  usePlayerStore.getState().play();
  return true;
}

/** The list of lyrics a track could use; picking one starts the preview (playing the song first, after asking). */
function LyricsChooser({ target }: { target: LyricsChangeTarget }) {
  const queryClient = useQueryClient();
  const router = useRouter();
  const pathname = usePathname();
  const { track: displayed, remote } = useDisplayedTrack();
  const { closeChooser, startPreview } = useLyricsChangeStore.getState();
  const [pending, setPending] = useState<LyricsCandidate | null>(null);
  const [starting, setStarting] = useState(false);
  const key = queryKeys.lyricsCandidates(target.trackId);
  const list = useQuery({ queryKey: key, queryFn: ({ signal }) => tracksApi.lyricsCandidates(target.trackId, false, signal), staleTime: 60_000 });
  const refresh = useMutation({
    mutationFn: () => tracksApi.lyricsCandidates(target.trackId, true),
    onSuccess: (data) => queryClient.setQueryData(key, data),
    onError: (error) => toast.error(errorMessage(error, "Couldn’t look the lyrics up.")),
  });

  const showLyrics = () => {
    const ui = useUiStore.getState();
    const visible = pathname === "/lyrics" || ui.fullScreenPlayerOpen || (ui.rightPanelOpen && ui.rightPanelTab === "lyrics");
    if (!visible) router.push("/lyrics");
  };
  const begin = (candidate: LyricsCandidate) => {
    startPreview(target, candidate);
    showLyrics();
  };
  const pick = (candidate: LyricsCandidate) => (displayed?.id === target.trackId ? begin(candidate) : setPending(candidate));
  const data = list.data;

  return (
    <Dialog open onOpenChange={(open) => !open && closeChooser()}>
      <DialogContent className="flex max-h-[92dvh] flex-col sm:max-w-xl" data-testid="lyrics-chooser">
        <DialogHeader>
          <DialogTitle>{pending ? "Play the song to preview?" : "Change lyrics"}</DialogTitle>
          <DialogDescription className="truncate">{target.title}</DialogDescription>
        </DialogHeader>
        {pending ? (
          remote ? (
            <p className="text-sm">Lyrics are previewed against the song as it plays. Play it on the device you’re controlling first, then pick the lyrics again.</p>
          ) : (
            <p className="text-sm">Lyrics are previewed against the song as it plays. It starts now, and your queue carries on after it.</p>
          )
        ) : (
          <div className="grid min-h-0 gap-3 overflow-y-auto">
            <p className="text-sm text-muted-foreground">Pick lyrics to try against the song. Nothing changes until you choose to use them.</p>
            {data && LRCLIB_NOTES[data.lrclib] && <p className="rounded-lg bg-muted px-3 py-2 text-xs">{LRCLIB_NOTES[data.lrclib]}</p>}
            {data && (data.lrclib === "unavailable" || data.lrclib === "error") && (
              <p role="alert" className="rounded-lg bg-warning/15 px-3 py-2 text-xs">
                Couldn’t reach LRCLIB{data.lrclib_error ? `: ${data.lrclib_error}` : ""}. The file’s lyrics and the stored ones are listed.
              </p>
            )}
            {data && (data.lrcred === "unavailable" || data.lrcred === "error") && (
              <p role="alert" className="rounded-lg bg-warning/15 px-3 py-2 text-xs">
                Couldn’t reach lrc.red{data.lrcred_error ? `: ${data.lrcred_error}` : ""}. Its lyrics aren’t listed this time.
              </p>
            )}
            {list.isPending ? (
              <div className="grid gap-2">
                {[0, 1, 2].map((i) => (
                  <Skeleton key={i} className="h-20" />
                ))}
              </div>
            ) : list.isError ? (
              <p role="alert" className="text-sm">
                {errorMessage(list.error, "Couldn’t list the lyrics.")}
              </p>
            ) : data && data.items.length === 0 ? (
              <p className="py-6 text-center text-sm text-muted-foreground">No lyrics found for this song.</p>
            ) : (
              <ul className="grid gap-2" aria-label="Lyrics to choose from">
                {data?.items.map((c) => <CandidateCard key={c.id} candidate={c} trackMs={data.duration_ms} onPick={() => pick(c)} />)}
              </ul>
            )}
          </div>
        )}
        <DialogFooter className="gap-2 sm:justify-between">
          {pending ? (
            <>
              <Button variant="ghost" onClick={() => setPending(null)}>
                Back
              </Button>
              {!remote && (
                <Button
                  disabled={starting}
                  onClick={async () => {
                    setStarting(true);
                    try {
                      if (await playNow(target.trackId)) begin(pending);
                    } catch (error) {
                      toast.error(errorMessage(error, "Couldn’t play the song."));
                    } finally {
                      setStarting(false);
                    }
                  }}
                >
                  <Play aria-hidden /> Play and preview
                </Button>
              )}
            </>
          ) : (
            <>
              <Button variant="ghost" onClick={() => refresh.mutate()} disabled={refresh.isPending || !data || data.lrclib === "disabled" || data.lrclib === "not_searched"}>
                <RefreshCw aria-hidden /> {refresh.isPending ? "Looking…" : "Look on LRCLIB again"}
              </Button>
              <Button variant="outline" onClick={closeChooser}>
                Close
              </Button>
            </>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

/**
 * Mounted once in the app shell: the chooser, the confirmation and the sync editor for the preview, the preview's
 * keyboard shortcuts, and its housekeeping (the song doesn't run into the next one; another song ends the preview).
 */
export function LyricsChangeHost() {
  const queryClient = useQueryClient();
  const chooser = useLyricsChangeStore((s) => s.chooser);
  const preview = useLyricsChangeStore((s) => s.preview);
  const step = useLyricsChangeStore((s) => s.step);
  const { setStep, endPreview, nudge, setOffset, setTapLine } = useLyricsChangeStore.getState();
  const { track: displayed, remote } = useDisplayedTrack();
  const position = usePositionReader();
  // Only followed during a preview, so the host doesn't render with every position update otherwise.
  const active = Boolean(preview);
  const localId = usePlayerStore((s) => (active ? (selectCurrentEntry(s)?.track.id ?? null) : null));
  const isPlaying = usePlayerStore((s) => active && s.isPlaying);
  const currentTime = usePlayerStore((s) => (active ? s.currentTime : 0));
  const duration = usePlayerStore((s) => (active ? s.duration : 0));
  const trackId = preview?.trackId ?? "";
  const stored = useQuery({ queryKey: queryKeys.lyrics(trackId), queryFn: () => tracksApi.lyrics(trackId), enabled: Boolean(preview) });
  const shownId = displayed?.id ?? null;
  const onTrack = Boolean(preview && shownId === preview.trackId);
  const wasOn = useRef(false);

  // Another song ends the preview (the person moved on); the official lyrics never changed.
  useEffect(() => {
    if (!preview) {
      wasOn.current = false;
      return;
    }
    if (onTrack) wasOn.current = true;
    else if (wasOn.current && shownId !== null) {
      wasOn.current = false;
      endPreview();
      toast.info("Lyrics preview closed: another song started. The lyrics weren’t changed.");
    }
  }, [preview, onTrack, shownId, endPreview]);

  // While previewing, the song stops at its end instead of running into the next one.
  useEffect(() => {
    if (preview && step === "preview" && !remote && localId === preview.trackId && isPlaying && duration > 0 && currentTime >= duration - 0.4) usePlayerStore.getState().pause();
  }, [preview, step, remote, localId, isPlaying, currentTime, duration]);

  // [ and ] nudge, T taps, 0 resets (only while the preview shows and nothing is open on top of it).
  useEffect(() => {
    if (!preview || !onTrack || step !== "preview" || chooser || !preview.candidate.synced) return;
    const onKey = (event: KeyboardEvent) => {
      if (isTypingTarget(event.target) || event.defaultPrevented) return;
      const action = previewShortcut(event);
      if (!action) return;
      event.preventDefault();
      event.stopPropagation();
      if (action.type === "nudge") nudge(action.delta);
      else if (action.type === "reset") setOffset(0);
      else {
        const now = position();
        const lines = preview.candidate.lines;
        const target = tapTarget(lines, now, preview.offsetMs, preview.tapLine);
        if (target === null) return;
        setOffset(tapOffset(lines[target].time_ms, now));
        setTapLine(null);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });

  const applied = (saved: Lyrics) => {
    queryClient.setQueryData(queryKeys.lyrics(saved.track_id), saved);
    void queryClient.invalidateQueries({ queryKey: queryKeys.lyricsCandidates(saved.track_id) });
    endPreview();
  };
  const candidate = preview?.candidate;
  const synced = Boolean(candidate?.synced);

  return (
    <>
      {chooser && <LyricsChooser key={chooser.trackId} target={chooser} />}
      {preview && candidate && (
        <ConfirmDialog
          open={step === "confirm"}
          onOpenChange={(open) => !open && setStep("preview")}
          title={candidate.instrumental ? "Mark the song as instrumental?" : synced ? "Use these lyrics?" : "Use these plain lyrics?"}
          description={
            <span className="grid gap-1.5" data-testid="lyrics-confirm-details">
              <span>{replaceNote(stored.data, candidate)}</span>
              {synced && <span>Timing: {preview.offsetMs === 0 ? "as timed." : `${previewOffsetLabel(preview.offsetMs).toLowerCase()}.`}</span>}
              <span>{keepNote(candidate)}</span>
            </span>
          }
          confirmLabel={candidate.instrumental ? "Mark as instrumental" : "Use these lyrics"}
          onConfirm={async () => {
            try {
              const saved = await tracksApi.chooseLyrics(preview.trackId, { candidate: candidate.id, offset_ms: synced ? preview.offsetMs : 0 });
              applied(saved);
              toast.success(candidate.instrumental ? "Marked as instrumental" : "Lyrics changed");
            } catch (error) {
              toast.error(errorMessage(error, "Couldn’t change the lyrics."));
              throw error;
            }
          }}
        />
      )}
      {preview && candidate && step === "sync" && (
        <LyricsSyncEditor
          key={`${preview.trackId}-${candidate.id}`}
          trackId={preview.trackId}
          trackTitle={preview.title}
          lyrics={candidateLyrics(candidate, preview.trackId, preview.offsetMs)}
          open
          onOpenChange={(open) => !open && setStep("preview")}
          save={(lrc) => tracksApi.chooseLyrics(preview.trackId, { candidate: candidate.id, lrc, offset_ms: 0 })}
          onSaved={applied}
        />
      )}
    </>
  );
}
