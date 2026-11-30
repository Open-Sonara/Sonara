"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, Check, Gauge, Keyboard, Pause, Play, RotateCcw, Undo2 } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { toast } from "sonner";
import { LyricLineText, useLyricsClock } from "@/components/player/lyric-line-text";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Textarea } from "@/components/ui/textarea";
import { tracksApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { Lyrics } from "@/lib/api/types";
import {
  clearFrom,
  compensate,
  counts,
  describeSelection,
  docFromLyrics,
  docText,
  firstUnmarked,
  isDone,
  markEnd,
  markStart,
  moveSelection,
  previewLines,
  replayRange,
  resumeAt,
  retext,
  setEdge,
  stamp,
  toLrc,
  type Cursor,
  type Edge,
  type MarkStyle,
  type Selection,
  type SyncDoc,
  type SyncMode,
} from "@/lib/lyrics/sync";
import { activeLineIndex } from "@/lib/player/lyrics";
import { readPosition } from "@/lib/player/position";
import { cn } from "@/lib/utils";
import { formatDuration } from "@/lib/utils/format";
import { effectiveSpeed, usePlaybackSettings } from "@/stores/playback-settings-store";
import { selectCurrentEntry, usePlayerStore } from "@/stores/player-store";
import { LatencyCalibration } from "./latency-calibration";
import { HoldFill, SyncFixer, SyncTimeline } from "./sync-timeline";
import { useDeviceWords } from "@/lib/desktop/use-device-words";

type Step = "text" | "sync" | "review";

interface SavedSettings {
  mode: SyncMode;
  style: MarkStyle;
  key: string;
  latency: number;
}

const SETTINGS_KEY = "sonara.lyrics-sync";
const DEFAULTS: SavedSettings = { mode: "words", style: "hold", key: "Space", latency: 0 };
const SPEEDS = ["0.5", "0.75", "1"] as const;
const HISTORY = 300;

function loadSettings(): SavedSettings {
  try {
    const raw = JSON.parse(window.localStorage.getItem(SETTINGS_KEY) ?? "{}") as Partial<SavedSettings>;
    return {
      mode: raw.mode === "lines" ? "lines" : "words",
      style: raw.style === "tap" ? "tap" : "hold",
      key: typeof raw.key === "string" && raw.key ? raw.key : DEFAULTS.key,
      latency: typeof raw.latency === "number" && raw.latency >= 0 && raw.latency <= 600 ? raw.latency : 0,
    };
  } catch {
    return DEFAULTS;
  }
}

function saveSettings(settings: SavedSettings) {
  try {
    window.localStorage.setItem(SETTINGS_KEY, JSON.stringify(settings));
  } catch {
    // A private window: the choices last until the editor closes.
  }
}

/** "Space", "KeyJ" → "J", "Digit1" → "1". */
export function keyLabel(code: string): string {
  if (code.startsWith("Key")) return code.slice(3);
  if (code.startsWith("Digit")) return code.slice(5);
  return code.replace(/([a-z])([A-Z])/g, "$1 $2");
}

function typing(target: EventTarget | null): boolean {
  const el = target as HTMLElement | null;
  return Boolean(el && (el.tagName === "INPUT" || el.tagName === "TEXTAREA" || el.tagName === "SELECT" || el.isContentEditable));
}

function inStrip(target: EventTarget | null): boolean {
  const el = target as Element | null;
  return Boolean(el && typeof el.closest === "function" && el.closest("[data-sync-strip]"));
}

/**
 * Sync lyrics while the song plays: press (and, holding, let go of) a key of your choice for each line or word.
 * Text first, then syncing with the song slowed down if you like, then a review to fix and preview before saving.
 * While a word is held, it fills up and the timeline under the lines draws it growing at the playhead; marks can be
 * selected there or in the list, nudged, dragged and replayed. The song is the one playing in this browser; the
 * result is saved as hand-edited enhanced LRC (or through `save`, for lyrics chosen in the preview).
 */
export function LyricsSyncEditor({
  trackId,
  trackTitle,
  lyrics,
  open,
  onOpenChange,
  onSaved,
  save: saveWith,
}: {
  trackId: string;
  trackTitle: string;
  lyrics: Lyrics | undefined;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onSaved?: (saved: Lyrics) => void;
  /** Saves the LRC instead of the usual hand edit (lyrics chosen in the preview keep where they came from). */
  save?: (lrc: string) => Promise<Lyrics>;
}) {
  const queryClient = useQueryClient();
  const [settings, setSettings] = useState<SavedSettings>(() => (typeof window === "undefined" ? DEFAULTS : loadSettings()));
  const [step, setStep] = useState<Step>("text");
  const [doc, setDoc] = useState<SyncDoc>(() => docFromLyrics(lyrics));
  const [text, setText] = useState(() => docText(docFromLyrics(lyrics)));
  const [cursor, setCursor] = useState<Cursor>({ line: 0, word: 0 });
  const [history, setHistory] = useState<{ doc: SyncDoc; cursor: Cursor }[]>([]);
  const [held, setHeld] = useState<Cursor | null>(null);
  const [heldSince, setHeldSince] = useState(0);
  const [capturing, setCapturing] = useState(false);
  const [calibrating, setCalibrating] = useState(false);
  const [selected, setSelected] = useState<Selection | null>(null);
  const [announcement, setAnnouncement] = useState("");
  const replaying = useRef<{ from: number; to: number; armed: boolean } | null>(null);
  const speedOverride = usePlaybackSettings((s) => s.speedOverride);
  const setSpeedOverride = usePlaybackSettings((s) => s.setSpeedOverride);
  const currentId = usePlayerStore((s) => selectCurrentEntry(s)?.track.id ?? null);
  const isPlaying = usePlayerStore((s) => s.isPlaying);
  const currentTime = usePlayerStore((s) => s.currentTime);
  const duration = usePlayerStore((s) => s.duration);
  const { play, pause, togglePlay, seek, seekBy } = usePlayerStore.getState();
  const onTrack = currentId === trackId;
  const words = useDeviceWords();
  const { mode, style, latency } = settings;
  const tally = counts(doc);

  const update = (patch: Partial<SavedSettings>) => {
    const next = { ...settings, ...patch };
    setSettings(next);
    saveSettings(next);
  };

  // A speed for syncing only; the listener's own setting comes back when the editor closes.
  useEffect(() => {
    if (!open) return;
    return () => usePlaybackSettings.getState().setSpeedOverride(null);
  }, [open]);

  // Don't let the song run into the next one while syncing.
  useEffect(() => {
    if (open && onTrack && isPlaying && duration > 0 && currentTime >= duration - 0.4) pause();
  }, [open, onTrack, isPlaying, currentTime, duration, pause]);

  // Replaying a line stops a little after it (once playback has reached the line).
  useEffect(() => {
    const range = replaying.current;
    if (!range) return;
    const at = currentTime * 1000;
    if (!range.armed) {
      if (isPlaying && at >= range.from - 250 && at < range.to) range.armed = true;
      return;
    }
    if (!isPlaying) replaying.current = null;
    else if (at >= range.to) {
      replaying.current = null;
      pause();
    }
  }, [currentTime, isPlaying, pause]);

  const record = () => setHistory((h) => [...h.slice(-HISTORY + 1), { doc, cursor }]);

  const markTime = () => {
    const position = readPosition();
    return position === null ? null : compensate(position * 1000, latency, effectiveSpeed());
  };

  const press = () => {
    if (step !== "sync" || !onTrack || held || isDone(doc, cursor)) return;
    if (!isPlaying) {
      play();
      return;
    }
    const t = markTime();
    if (t === null) return;
    record();
    const result = markStart(doc, cursor, t, mode, style);
    setDoc(result.doc);
    if (mode === "words" && style === "hold") {
      setHeld(cursor);
      setHeldSince(performance.now());
    }
    setCursor(result.cursor);
    // Announced once a line is done, not on every word.
    if (result.cursor.line !== cursor.line) setAnnouncement(`Line ${cursor.line + 1} marked.`);
  };

  const release = () => {
    if (!held) return;
    const t = markTime();
    if (t !== null) setDoc((d) => markEnd(d, held, t));
    setHeld(null);
  };

  const undo = () => {
    const last = history[history.length - 1];
    if (!last) return;
    setHistory((h) => h.slice(0, -1));
    setDoc(last.doc);
    setCursor(last.cursor);
    setHeld(null);
  };

  /** A fix to the marks (undoable), announced politely. */
  const fix = (next: SyncDoc, note: string) => {
    if (next === doc) return;
    record();
    setDoc(next);
    setAnnouncement(note);
  };
  const fixEdge = (sel: Selection, edge: Edge, ms: number) => {
    const next = setEdge(doc, sel, edge, ms);
    fix(next, describeSelection(next, sel));
  };
  const fixMove = (sel: Selection, delta: number) => {
    const next = moveSelection(doc, sel, delta);
    fix(next, describeSelection(next, sel));
  };
  const replay = (line: number) => {
    const range = replayRange(doc, line);
    if (!range || !onTrack) return;
    replaying.current = { ...range, armed: false };
    seek(range.from / 1000);
    play();
  };

  const syncFrom = (line: number) => {
    record();
    const result = clearFrom(doc, line);
    setDoc(result.doc);
    setCursor(result.cursor);
    setHeld(null);
    seek(resumeAt(result.doc, line) / 1000);
    play();
  };

  // Keys: the chosen key marks (press, and let go when holding), Backspace undoes, Enter plays or pauses,
  // the arrows go back or forward 3 seconds. Captured before buttons so the key never clicks a focused button.
  useEffect(() => {
    if (!open || step !== "sync" || calibrating) return;
    const down = (e: KeyboardEvent) => {
      if (capturing) {
        e.preventDefault();
        e.stopPropagation();
        if (e.code !== "Escape" && e.code !== "Backspace" && e.code !== "Enter") update({ key: e.code });
        setCapturing(false);
        return;
      }
      if (typing(e.target)) return;
      // The timeline's marks and edges use the arrow keys themselves.
      if (inStrip(e.target) && (e.code === "ArrowLeft" || e.code === "ArrowRight")) return;
      if (e.code === settings.key) {
        e.preventDefault();
        e.stopPropagation();
        if (!e.repeat) press();
      } else if (e.code === "Backspace" || e.code === "Enter" || e.code === "ArrowLeft" || e.code === "ArrowRight") {
        e.preventDefault();
        e.stopPropagation(); // not the player's own shortcuts as well
        if (e.code === "Backspace") undo();
        else if (e.code === "Enter") togglePlay();
        else seekBy(e.code === "ArrowLeft" ? -3 : 3);
      }
    };
    const up = (e: KeyboardEvent) => {
      if (e.code !== settings.key || typing(e.target)) return;
      e.preventDefault();
      e.stopPropagation();
      release();
    };
    window.addEventListener("keydown", down, true);
    window.addEventListener("keyup", up, true);
    return () => {
      window.removeEventListener("keydown", down, true);
      window.removeEventListener("keyup", up, true);
    };
  });

  const start = () => {
    const next = retext(doc, text);
    setDoc(next);
    setHistory([]);
    const first = firstUnmarked(next, mode);
    setCursor(first);
    if (isDone(next, first)) {
      setStep("review");
      return;
    }
    setStep("sync");
    if (onTrack && first.line > 0) seek(resumeAt(next, first.line) / 1000);
  };

  const save = useMutation({
    mutationFn: () => (saveWith ? saveWith(toLrc(doc, mode)) : tracksApi.saveLyrics(trackId, { lrc: toLrc(doc, mode), language: lyrics?.language ?? null })),
    onSuccess: (saved) => {
      queryClient.setQueryData(queryKeys.lyrics(trackId), saved);
      toast.success(saved.word_synced ? "Saved: these lyrics now light up word by word" : "Synced lyrics saved", {
        description: saved.share === "available" ? "You can share them with LRCLIB from the lyrics panel." : undefined,
      });
      onSaved?.(saved);
      onOpenChange(false);
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t save the lyrics.")),
  });

  const partial = mode === "words" ? doc.lines.filter((l) => l.start !== null && l.words.some((w) => w.start === null)).length : 0;
  const ready = tally.lines > 0 && tally.linesMarked === tally.lines;

  return (
    <Dialog open={open} onOpenChange={(next) => !save.isPending && onOpenChange(next)}>
      <DialogContent className="flex max-h-[94dvh] flex-col gap-3 sm:max-w-3xl" data-testid="lyrics-sync-editor" data-step={step}>
        <DialogHeader>
          <DialogTitle>Sync lyrics</DialogTitle>
          <DialogDescription className="truncate">{trackTitle}</DialogDescription>
        </DialogHeader>

        {!onTrack && (
          <p role="alert" className="rounded-lg bg-warning/15 px-3 py-2 text-sm">
            This song isn’t playing {words.on} any more. Play it here to keep syncing.
          </p>
        )}

        {calibrating ? (
          <LatencyCalibration
            markKey={settings.key}
            onDone={(ms) => {
              if (ms !== null) update({ latency: ms });
              setCalibrating(false);
            }}
          />
        ) : step === "text" ? (
          <TextStep
            text={text}
            onText={setText}
            mode={mode}
            style={style}
            onSettings={update}
          />
        ) : step === "sync" ? (
          <div className="grid min-h-0 flex-1 gap-3 overflow-y-auto">
            <div className="flex flex-wrap items-center gap-2" role="group" aria-label="Playback">
              <Button size="icon" variant="outline" aria-label={isPlaying ? "Pause" : "Play"} onClick={togglePlay} disabled={!onTrack}>
                {isPlaying ? <Pause aria-hidden /> : <Play aria-hidden />}
              </Button>
              <span className="min-w-24 text-sm tabular-nums text-muted-foreground" aria-live="off">
                {formatDuration(currentTime)} / {formatDuration(duration)}
              </span>
              <SelectField
                aria-label="Speed"
                className="w-28"
                value={String(speedOverride ?? 1) as (typeof SPEEDS)[number]}
                onValueChange={(v) => setSpeedOverride(v === "1" ? null : Number(v))}
                options={SPEEDS.map((v) => ({ value: v, label: `${v}× speed` }))}
              />
              <Button size="sm" variant="outline" onClick={() => setCapturing(true)} aria-describedby="sync-key-hint">
                <Keyboard aria-hidden /> {capturing ? "Press a key…" : `Key: ${keyLabel(settings.key)}`}
              </Button>
              <Button size="sm" variant="outline" onClick={() => setCalibrating(true)}>
                <Gauge aria-hidden /> Delay {latency} ms
              </Button>
              <Button size="sm" variant="ghost" onClick={undo} disabled={history.length === 0}>
                <Undo2 aria-hidden /> Undo
              </Button>
            </div>
            <p id="sync-key-hint" className="text-xs text-muted-foreground">
              {mode === "words"
                ? style === "hold"
                  ? `Hold ${keyLabel(settings.key)} while each word is sung.`
                  : `Press ${keyLabel(settings.key)} as each word starts.`
                : `Press ${keyLabel(settings.key)} as each line starts.`}{" "}
              Backspace undoes, Enter plays or pauses, the arrow keys go back or forward 3 s.
            </p>
            <SyncTimeline
              trackId={trackId}
              doc={doc}
              mode={mode}
              style={style}
              held={held ? { cursor: held, since: heldSince } : null}
              selected={selected}
              playing={isPlaying}
              durationMs={duration * 1000}
              disabled={!onTrack}
              onSelect={setSelected}
              onEdge={fixEdge}
              onMove={fixMove}
              onSeek={(ms) => seek(ms / 1000)}
            />
            <SyncFixer doc={doc} mode={mode} selected={selected} onChange={fix} onSelect={setSelected} onReplay={replay} disabled={!onTrack} />
            <SyncLines doc={doc} cursor={cursor} held={held} heldSince={heldSince} mode={mode} selected={selected} onSelect={setSelected} onSyncFrom={syncFrom} disabled={!onTrack} />
            <Button
              size="lg"
              className="h-16 select-none text-base touch-none"
              disabled={!onTrack || isDone(doc, cursor)}
              onPointerDown={(e) => {
                e.preventDefault();
                press();
              }}
              onPointerUp={release}
              onPointerLeave={release}
              onPointerCancel={release}
              onKeyDown={(e) => e.preventDefault()}
              data-testid="sync-mark"
              data-held={held ? "true" : undefined}
            >
              {isDone(doc, cursor)
                ? "Every line is marked"
                : !isPlaying
                  ? "Press to start the song"
                  : mode === "words"
                    ? style === "hold"
                      ? held
                        ? `Marking “${doc.lines[held.line]?.words[held.word]?.text.trim() ?? ""}”: let go when it ends`
                        : "Hold while the word is sung"
                      : "Tap as the word starts"
                    : "Tap as the line starts"}
            </Button>
            <p className="text-xs text-muted-foreground" aria-live="polite">
              {mode === "words" ? `${tally.wordsMarked} of ${tally.words} words` : `${tally.linesMarked} of ${tally.lines} lines`} marked
            </p>
          </div>
        ) : (
          <div className="grid min-h-0 flex-1 gap-3 overflow-y-auto">
            <SyncTimeline
              trackId={trackId}
              doc={doc}
              mode={mode}
              style={style}
              held={null}
              selected={selected}
              playing={isPlaying}
              durationMs={duration * 1000}
              disabled={!onTrack}
              onSelect={setSelected}
              onEdge={fixEdge}
              onMove={fixMove}
              onSeek={(ms) => seek(ms / 1000)}
            />
            <SyncFixer doc={doc} mode={mode} selected={selected} onChange={fix} onSelect={setSelected} onReplay={replay} allowEverything disabled={!onTrack} />
            <ReviewStep doc={doc} mode={mode} selected={selected} onSelect={setSelected} onReplay={replay} />
          </div>
        )}
        <p className="sr-only" aria-live="polite" data-testid="sync-announcer">
          {announcement}
        </p>

        {!calibrating && (
          <DialogFooter className="gap-2 sm:justify-between">
            <div className="flex gap-2">
              {step !== "text" && (
                <Button variant="ghost" onClick={() => setStep(step === "review" ? "sync" : "text")}>
                  <ArrowLeft aria-hidden /> {step === "review" ? "Back to syncing" : "Edit text"}
                </Button>
              )}
            </div>
            <div className="flex flex-wrap items-center justify-end gap-2">
              {step === "text" && (
                <Button onClick={start} disabled={!text.trim()}>
                  Start syncing
                </Button>
              )}
              {step === "sync" && (
                <Button variant="outline" onClick={() => setStep("review")} disabled={tally.linesMarked === 0}>
                  Review
                </Button>
              )}
              {step === "review" && (
                <>
                  {partial > 0 && <span className="text-xs text-muted-foreground">{partial} lines will be timed by line only</span>}
                  {!ready && <span className="text-xs text-muted-foreground">{tally.lines - tally.linesMarked} lines still need a time</span>}
                  <Button onClick={() => save.mutate()} disabled={!ready || save.isPending}>
                    <Check aria-hidden /> {save.isPending ? "Saving…" : "Save"}
                  </Button>
                </>
              )}
            </div>
          </DialogFooter>
        )}
      </DialogContent>
    </Dialog>
  );
}

function TextStep({
  text,
  onText,
  mode,
  style,
  onSettings,
}: {
  text: string;
  onText: (text: string) => void;
  mode: SyncMode;
  style: MarkStyle;
  onSettings: (patch: Partial<SavedSettings>) => void;
}) {
  const lines = text.split(/\r?\n/).filter((l) => l.trim()).length;
  return (
    <div className="grid min-h-0 flex-1 gap-3 overflow-y-auto">
      <FormField label="Lyrics" hint={`${lines} lines. One line per row; blank rows are left out. Lines already timed keep their times.`}>
        {(control) => <Textarea {...control} value={text} onChange={(e) => onText(e.target.value)} className="min-h-56 text-sm" spellCheck={false} maxLength={100_000} />}
      </FormField>
      <div className="grid gap-3 sm:grid-cols-2">
        <FormField label="Sync">
          {(control) => (
            <SelectField<SyncMode>
              {...control}
              value={mode}
              onValueChange={(m) => onSettings({ mode: m })}
              options={[
                { value: "words", label: "Word by word" },
                { value: "lines", label: "Line by line" },
              ]}
            />
          )}
        </FormField>
        {mode === "words" && (
          <FormField label="How you mark words">
            {(control) => (
              <SelectField<MarkStyle>
                {...control}
                value={style}
                onValueChange={(s) => onSettings({ style: s })}
                options={[
                  { value: "hold", label: "Hold while each word is sung" },
                  { value: "tap", label: "Tap as each word starts (easier for fast songs)" },
                ]}
              />
            )}
          </FormField>
        )}
      </div>
      <p className="text-xs text-muted-foreground">
        Tip: sync the lines first, then go word by word; slowing the song down helps with fast parts. Calibrate the delay once per device
        (Bluetooth headphones add a lot).
      </p>
    </div>
  );
}

function SyncLines({
  doc,
  cursor,
  held,
  heldSince,
  mode,
  selected,
  onSelect,
  onSyncFrom,
  disabled,
}: {
  doc: SyncDoc;
  cursor: Cursor;
  held: Cursor | null;
  heldSince: number;
  mode: SyncMode;
  selected: Selection | null;
  onSelect: (sel: Selection | null) => void;
  onSyncFrom: (line: number) => void;
  disabled: boolean;
}) {
  const listRef = useRef<HTMLOListElement>(null);
  const focusLine = Math.min(cursor.line, doc.lines.length - 1);
  useEffect(() => {
    listRef.current?.querySelector<HTMLElement>(`[data-line="${focusLine}"]`)?.scrollIntoView({ block: "center" });
  }, [focusLine]);
  return (
    <ol ref={listRef} className="grid max-h-[40dvh] min-h-40 gap-1 overflow-y-auto rounded-xl border p-2" aria-label="Lines" data-testid="sync-lines">
      {doc.lines.map((line, i) => {
        const current = i === cursor.line;
        return (
          <li key={i} data-line={i} className={cn("group flex items-start gap-2 rounded-lg px-2 py-1", current && "bg-accent")} aria-current={current ? "true" : undefined}>
            {line.start !== null ? (
              <button
                type="button"
                className={cn(
                  "w-14 shrink-0 rounded pt-1 text-left text-xs tabular-nums text-muted-foreground outline-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring",
                  selected?.line === i && selected.word === null && "bg-primary text-primary-foreground hover:text-primary-foreground",
                )}
                onClick={() => onSelect(selected?.line === i && selected.word === null ? null : { line: i, word: null })}
                aria-label={`Select line ${i + 1}, at ${stamp(line.start).slice(1, -1)}`}
                aria-pressed={selected?.line === i && selected.word === null}
              >
                {stamp(line.start).slice(1, -1)}
              </button>
            ) : (
              <span className="w-14 shrink-0 pt-1 text-xs tabular-nums text-muted-foreground">—</span>
            )}
            <span className={cn("min-w-0 flex-1", current ? "text-lg font-semibold" : "text-sm", i > cursor.line && "text-muted-foreground")}>
              {mode === "words"
                ? line.words.map((w, j) => {
                    const isNext = current && j === cursor.word;
                    const isHeld = held?.line === i && held.word === j;
                    const isSelected = selected?.line === i && selected.word === j;
                    return (
                      <span
                        key={j}
                        className={cn(
                          "relative rounded px-0.5",
                          w.start !== null && "text-foreground",
                          isHeld && "ring-2 ring-primary",
                          isSelected && !isHeld && "bg-primary/20 ring-1 ring-primary",
                          isNext && !isHeld && "underline decoration-2 underline-offset-4",
                          w.start === null && !isNext && !isHeld && "opacity-60",
                        )}
                        onClick={w.start !== null && !isHeld ? () => onSelect(isSelected ? null : { line: i, word: j }) : undefined}
                        data-marked={w.start !== null ? "true" : undefined}
                        data-recording={isHeld ? "true" : undefined}
                      >
                        {isHeld && <HoldFill since={heldSince} text={w.text} />}
                        <span className="relative">{w.text}</span>
                      </span>
                    );
                  })
                : line.text}
            </span>
            <Button
              size="sm"
              variant="ghost"
              className="sm:opacity-0 sm:group-hover:opacity-100 sm:focus-visible:opacity-100"
              onClick={() => onSyncFrom(i)}
              disabled={disabled}
              aria-label={`Sync again from line ${i + 1}`}
            >
              <RotateCcw aria-hidden /> From here
            </Button>
          </li>
        );
      })}
    </ol>
  );
}

function ReviewStep({
  doc,
  mode,
  selected,
  onSelect,
  onReplay,
}: {
  doc: SyncDoc;
  mode: SyncMode;
  selected: Selection | null;
  onSelect: (s: Selection | null) => void;
  onReplay: (line: number) => void;
}) {
  const currentTime = usePlayerStore((s) => s.currentTime);
  const isPlaying = usePlayerStore((s) => s.isPlaying);
  const lines = useMemo(() => previewLines(doc, mode), [doc, mode]);
  const previewRef = useRef<HTMLOListElement>(null);
  const active = activeLineIndex(lines, currentTime * 1000);
  useLyricsClock(previewRef, currentTime, isPlaying, 0, true);
  const prefs = useMemo(() => ({ word_highlight: true, estimate_words: false }), []);
  return (
    <div className="grid gap-3 sm:grid-cols-2">
      <div className="grid min-h-0 content-start gap-2">
        <ol className="grid max-h-[46dvh] gap-1 overflow-y-auto rounded-xl border p-2" aria-label="Timings" data-testid="sync-review">
          {doc.lines.map((line, i) => (
            <li key={i} className="grid gap-1 rounded-lg px-2 py-1 hover:bg-accent/60">
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  className={cn("w-16 rounded text-left text-xs tabular-nums outline-none focus-visible:ring-2 focus-visible:ring-ring", selected?.line === i && selected.word === null && "bg-primary text-primary-foreground")}
                  onClick={() => onSelect({ line: i, word: null })}
                  aria-label={`Select line ${i + 1}`}
                  aria-pressed={selected?.line === i && selected.word === null}
                >
                  {line.start !== null ? stamp(line.start).slice(1, -1) : "no time"}
                </button>
                <span className="min-w-0 flex-1 truncate text-sm">{line.text}</span>
                <Button size="icon-sm" variant="ghost" aria-label={`Play line ${i + 1}`} disabled={line.start === null} onClick={() => onReplay(i)}>
                  <Play aria-hidden />
                </Button>
              </div>
              {mode === "words" && (
                <div className="flex flex-wrap gap-1 pl-16">
                  {line.words.map((w, j) => (
                    <button
                      key={j}
                      type="button"
                      onClick={() => onSelect({ line: i, word: j })}
                      disabled={w.start === null}
                      aria-pressed={selected?.line === i && selected.word === j}
                      className={cn(
                        "rounded border px-1 text-xs outline-none focus-visible:ring-2 focus-visible:ring-ring",
                        selected?.line === i && selected.word === j && "border-primary bg-primary text-primary-foreground",
                        w.start === null && "border-dashed text-muted-foreground",
                      )}
                      title={w.start !== null ? stamp(w.start).slice(1, -1) : "no time"}
                    >
                      {w.text.trim()}
                    </button>
                  ))}
                </div>
              )}
            </li>
          ))}
        </ol>
      </div>
      <div className="grid min-h-0 content-start gap-2">
        <p className="text-xs text-muted-foreground">Preview: play the song to see it light up.</p>
        <ol ref={previewRef} className="grid max-h-[50dvh] gap-1 overflow-y-auto rounded-xl border p-3" aria-label="Preview" data-testid="sync-preview">
          {lines.map((line, i) => (
            <li key={i} className={cn("text-lg font-semibold leading-tight", i === active ? "text-foreground" : "text-muted-foreground")}>
              <LyricLineText line={line} nextMs={lines[i + 1]?.time_ms ?? null} active={i === active} prefs={prefs} />
            </li>
          ))}
        </ol>
      </div>
    </div>
  );
}
