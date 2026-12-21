/**
 * Sonara Visualizer (Phase 44): what the page shows the engine's stage besides the sound (`stage.setMedia`): lyrics in
 * the engine's shape, the theme's fonts as real family names, where the stage goes beside an embedded video player,
 * and the small shifts of ambient mode. Pure except `stageFonts`, which reads styles in the browser.
 * Not desktop-synced; no `next/*` imports.
 */
import type { Lyrics } from "@/lib/api/types";
import { lineWordTimings } from "@/lib/player/lyrics";
import type { LyricsPrefs } from "@/lib/player/lyrics-display";
import type { Insets, StageMedia } from "@/lib/visualizer/render/types";

// --- lyrics -------------------------------------------------------------------------------------------------------------

/** What has to stand in the picture under lyrics from a source that asks for credit; null for the person's own. */
export function lyricsCredit(lyrics: Pick<Lyrics, "source">): string | null {
  switch (lyrics.source) {
    case "lrcred":
      return "Lyrics: lrc.red";
    case "lrclib":
    case "lrclib_original":
      return "Lyrics: LRCLIB";
    default:
      return null;
  }
}

/**
 * The song's lyrics for the picture, null when there are none. Words light up where the lyrics time them and the person
 * wants that (`word_highlight`); lines timed as a whole get estimated words only with `estimate_words`, and the picture
 * says they are estimated. The song's own offset goes along; the engine adds it.
 */
export function stageLyrics(lyrics: Lyrics | null | undefined, prefs: Pick<LyricsPrefs, "word_highlight" | "estimate_words">): StageMedia["lyrics"] {
  if (!lyrics || lyrics.status !== "found") return null;
  const credit = lyricsCredit(lyrics);
  const lines = lyrics.lines ?? [];
  if (lyrics.synced && lines.length) {
    return {
      synced: true,
      lines: lines.map((line, i) => {
        const timed = lineWordTimings(line, lines[i + 1]?.time_ms ?? null, prefs);
        const words = timed?.words.length ? timed.words : null;
        return {
          start_ms: line.time_ms,
          // Without words the engine decides how long a line lasts, so a long pause after it stays a pause.
          end_ms: words ? words[words.length - 1].end : null,
          text: line.text,
          words: words?.map((w) => ({ start_ms: w.start, end_ms: w.end, text: w.text })) ?? null,
          estimated: Boolean(words && timed?.estimated),
        };
      }),
      plain: lyrics.plain,
      offsetMs: lyrics.offset_ms ?? 0,
      credit,
    };
  }
  const plain = lyrics.plain?.trim() ? lyrics.plain : lines.map((l) => l.text).join("\n");
  if (!plain.trim()) return null;
  return { synced: false, lines: [], plain, offsetMs: 0, credit };
}

// --- fonts --------------------------------------------------------------------------------------------------------------

const FALLBACK = "ui-sans-serif, system-ui, sans-serif";

/**
 * The theme's heading and text fonts as family lists a canvas understands, once they have loaded (or after `waitMs`).
 * Call it again after a theme change and give the stage the new object.
 */
export async function stageFonts(root: HTMLElement = document.body, waitMs = 2500): Promise<StageMedia["fonts"]> {
  const familyOf = (variable: string): string => {
    const probe = document.createElement("span");
    probe.style.cssText = `position:absolute;visibility:hidden;font-family:var(${variable}), ${FALLBACK}`;
    root.appendChild(probe);
    const family = getComputedStyle(probe).fontFamily;
    probe.remove();
    // A browser that doesn't resolve the variable (or a test) gets the plain list.
    return family.trim() && !family.includes("var(") ? family.trim() : FALLBACK;
  };
  const fonts = { display: familyOf("--font-heading"), body: familyOf("--font-sans") };
  if (typeof document.fonts?.load === "function") {
    const loads = [`700 40px ${fonts.display}`, `600 40px ${fonts.display}`, `400 20px ${fonts.body}`, `500 20px ${fonts.body}`].map((font) => document.fonts.load(font).catch(() => []));
    await Promise.race([Promise.all(loads), new Promise((done) => setTimeout(done, waitMs))]);
  }
  return fonts;
}

// --- beside an embedded player ------------------------------------------------------------------------------------------

export interface Box {
  x: number;
  y: number;
  width: number;
  height: number;
}

/** The smallest player YouTube and the others allow, and the least room a picture beside it is worth. */
const PLAYER_MIN = { width: 356, height: 200 };
const STAGE_MIN = 160;

/**
 * Splits a box (CSS pixels) into an embedded player (16:9, at least 356 × 200) and the picture beside it: side by side on
 * wide boxes, one above the other on tall ones. `stage` is null when there is no room for both: then the player alone.
 * The two never overlap, so no pixel of the picture lies over the player.
 */
export function besideVideo(width: number, height: number, gap = 12): { video: Box; stage: Box | null } {
  const alone = (): { video: Box; stage: null } => {
    const w = Math.min(width, (height * 16) / 9);
    const h = (w * 9) / 16;
    return { video: { x: (width - w) / 2, y: (height - h) / 2, width: w, height: h }, stage: null };
  };
  if (width / Math.max(1, height) >= 1.25) {
    const w = Math.max(PLAYER_MIN.width, Math.min(width * 0.62, (height * 16) / 9));
    const h = (w * 9) / 16;
    const rest = width - w - gap;
    if (rest < STAGE_MIN || h > height) return alone();
    return { video: { x: 0, y: (height - h) / 2, width: w, height: h }, stage: { x: w + gap, y: 0, width: rest, height } };
  }
  const w = width;
  const h = (w * 9) / 16;
  const rest = height - h - gap;
  if (h < PLAYER_MIN.height || rest < STAGE_MIN) return alone();
  return { video: { x: 0, y: 0, width: w, height: h }, stage: { x: 0, y: h + gap, width: w, height: rest } };
}

// --- ambient mode -------------------------------------------------------------------------------------------------------

/**
 * Insets that move a little every few minutes, so text that stays (a clock, a title) doesn't burn into a screen.
 * At most `most` (a share of the picture) from where it would be; `base` = what the page covers anyway.
 */
export function ambientInsets(now: Date | number, base: Insets = { top: 0, right: 0, bottom: 0, left: 0 }, most = 0.024): Insets {
  const step = Math.floor((typeof now === "number" ? now : now.getTime()) / 180_000);
  const x = ((step % 5) - 2) / 2;
  const y = ((Math.floor(step / 5) % 3) - 1) / 1;
  const cap = (v: number) => Math.min(0.45, Math.max(0, v));
  return {
    left: cap(base.left + Math.max(0, x) * most),
    right: cap(base.right + Math.max(0, -x) * most),
    top: cap(base.top + Math.max(0, y) * most),
    bottom: cap(base.bottom + Math.max(0, -y) * most),
  };
}
