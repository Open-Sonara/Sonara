/** Widths of text without a browser, so labels can be placed (and tested) before anything is drawn. Errs on the wide side. */

const NARROW = /[ilI.,:;'’|!()[\]{}fjrt\s]/;
const WIDE = /[mwMW@%&—…]/;
// CJK, kana, hangul, full-width forms and emoji take a whole em.
const FULL = /[\u1100-\u115f\u2e80-\ua4cf\uac00-\ud7a3\uf900-\ufaff\ufe30-\ufe4f\uff00-\uff60\uffe0-\uffe6]|[\u{1f000}-\u{1faff}]|[\u{20000}-\u{3fffd}]/u;

/** About how wide `text` is at `size` px in the interface's font. */
export function textWidth(text: string, size = 11): number {
  let em = 0;
  for (const ch of text) {
    if (FULL.test(ch)) em += 1.05;
    else if (NARROW.test(ch)) em += 0.34;
    else if (WIDE.test(ch)) em += 0.9;
    else if (ch >= "A" && ch <= "Z") em += 0.68;
    else em += 0.58;
  }
  return em * size;
}

/** `text` if it fits in `width`, shortened with "…" if at least two letters still fit, otherwise "". */
export function fitText(text: string, width: number, size = 11): string {
  if (textWidth(text, size) <= width) return text;
  const letters = Array.from(text);
  const dots = textWidth("…", size);
  let used = 0;
  let n = 0;
  for (const ch of letters) {
    used += textWidth(ch, size);
    if (used + dots > width) break;
    n++;
  }
  return n >= 2 ? `${letters.slice(0, n).join("").trimEnd()}…` : "";
}

/** `text` on at most `lines` lines of `width`, broken between words; the last one is shortened if need be. [] when nothing fits. */
export function wrapText(text: string, width: number, size = 11, lines = 2): string[] {
  const out: string[] = [];
  let rest = text.trim();
  while (rest && out.length < lines - 1 && textWidth(rest, size) > width) {
    const words = rest.split(/\s+/);
    let line = "";
    while (words.length && textWidth(line ? `${line} ${words[0]}` : words[0], size) <= width) line = line ? `${line} ${words.shift()}` : words.shift()!;
    if (!line) break;
    out.push(line);
    rest = words.join(" ");
  }
  const last = fitText(rest, width, size);
  return last ? [...out, last] : out;
}

export interface Span {
  /** The middle of the label. */
  at: number;
  width: number;
}

/**
 * Which labels along an axis to show so none touch: the first that fits in every step of "every nth", so what's left
 * is evenly spread (never 1, 2, 4, 7). Labels outside `lo`–`hi` are left out.
 */
export function everyNth(spans: readonly Span[], gap = 8, lo = -Infinity, hi = Infinity): boolean[] {
  const fits = (n: number) => {
    let end = -Infinity;
    return spans.every((s, i) => {
      if (i % n !== 0) return true;
      const ok = s.at - s.width / 2 >= end + gap;
      end = s.at + s.width / 2;
      return ok;
    });
  };
  let n = 1;
  while (n < spans.length && !fits(n)) n++;
  return spans.map((s, i) => i % n === 0 && s.at - s.width / 2 >= lo - 0.5 && s.at + s.width / 2 <= hi + 0.5);
}

/**
 * Moves labels apart along a line: each keeps at least `gap` (middle to middle) to the next, stays between `lo` and
 * `hi`, and moves as little as that takes. Null when they can't all fit.
 */
export function spreadLabels(positions: readonly number[], gap: number, lo: number, hi: number): number[] | null {
  const n = positions.length;
  if (n === 0) return [];
  if ((n - 1) * gap > hi - lo) return null;
  const order = positions.map((_, i) => i).sort((a, b) => positions[a] - positions[b] || a - b);
  const at = order.map((i) => Math.min(hi, Math.max(lo, positions[i])));
  // Groups that touch move together, around the middle of where their members belong.
  type Group = { from: number; to: number; start: number };
  const groups: Group[] = [];
  const startOf = (from: number, to: number) => {
    let sum = 0;
    for (let k = from; k <= to; k++) sum += at[k] - (k - from) * gap;
    return Math.min(hi - (to - from) * gap, Math.max(lo, sum / (to - from + 1)));
  };
  for (let k = 0; k < n; k++) {
    let g: Group = { from: k, to: k, start: at[k] };
    while (groups.length) {
      const prev = groups[groups.length - 1];
      if (prev.start + (prev.to - prev.from + 1) * gap <= g.start + 1e-9) break;
      groups.pop();
      g = { from: prev.from, to: g.to, start: startOf(prev.from, g.to) };
    }
    groups.push(g);
  }
  const out = new Array<number>(n);
  for (const g of groups) for (let k = g.from; k <= g.to; k++) out[order[k]] = g.start + (k - g.from) * gap;
  return out;
}
