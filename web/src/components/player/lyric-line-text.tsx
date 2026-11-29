"use client";

import { Fragment, useEffect, useMemo, useRef, type CSSProperties, type RefObject } from "react";
import type { LyricsLine } from "@/lib/api/types";
import { lineWordTimings } from "@/lib/player/lyrics";
import { effectiveSpeed } from "@/stores/playback-settings-store";

/** Between two playback updates the clock runs on for at most this long (a stalled stream doesn't race ahead). */
const MAX_EXTRAPOLATION_MS = 1000;

/**
 * Keeps `--lyrics-t` (the playback position in ms, lyrics offset taken off) on `target`, smoothly: the player reports
 * its position a few times a second, so in between the clock runs on with the wall clock. Words in the current line
 * read it in CSS, so nothing re-renders every frame.
 */
export function useLyricsClock(target: RefObject<HTMLElement | null>, seconds: number, playing: boolean, offsetMs: number, enabled: boolean) {
  const anchor = useRef({ seconds, at: 0 });

  useEffect(() => {
    anchor.current = { seconds, at: performance.now() };
    if (enabled && !playing) target.current?.style.setProperty("--lyrics-t", String(Math.round(seconds * 1000 - offsetMs)));
  }, [seconds, playing, offsetMs, enabled, target]);

  useEffect(() => {
    const el = target.current;
    if (!enabled || !el) return;
    if (!playing) {
      el.style.setProperty("--lyrics-t", String(Math.round(anchor.current.seconds * 1000 - offsetMs)));
      return;
    }
    let frame = 0;
    const tick = () => {
      const { seconds: at, at: since } = anchor.current;
      const ahead = Math.min(MAX_EXTRAPOLATION_MS, Math.max(0, performance.now() - since)) * effectiveSpeed();
      el.style.setProperty("--lyrics-t", String(Math.round(at * 1000 + ahead - offsetMs)));
      frame = requestAnimationFrame(tick);
    };
    frame = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(frame);
  }, [playing, offsetMs, enabled, target]);
}

/**
 * A lyric line's text. The current line lights up word by word when it has word timings (or the listener asked for
 * an estimate): each word is drawn dim with a full-strength copy on top, revealed as `--lyrics-t` passes through it.
 */
export function LyricLineText({
  line,
  nextMs,
  active,
  prefs,
}: {
  line: LyricsLine;
  nextMs: number | null;
  active: boolean;
  prefs: { word_highlight: boolean; estimate_words: boolean };
}) {
  const timings = useMemo(() => (active ? lineWordTimings(line, nextMs, prefs) : null), [active, line, nextMs, prefs]);
  if (!timings || timings.words.length === 0) return <>{line.text || "♪"}</>;
  return (
    <span data-words={timings.estimated ? "estimated" : "exact"}>
      {timings.words.map((word, i) => {
        const core = word.text.trimEnd();
        const space = word.text.slice(core.length);
        const style = { "--ws": word.start, "--we": word.end } as CSSProperties;
        return (
          <Fragment key={`${word.start}-${i}`}>
            <span className="lyric-word" style={style} data-start={word.start} data-end={word.end}>
              <span className="lyric-word-dim">{core}</span>
              <span className="lyric-word-fill" aria-hidden>
                {core}
              </span>
            </span>
            {space}
          </Fragment>
        );
      })}
    </span>
  );
}
