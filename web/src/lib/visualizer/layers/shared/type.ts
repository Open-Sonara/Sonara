/**
 * Setting text: where lines break in any script, balanced so that no word stands alone, in the right order for scripts
 * that run from the right, and where each word stands (karaoke fills them one by one). Pure: widths come from outside.
 */

/** A word (or a syllable-long part of Chinese, Japanese, Thai …) that is drawn in one piece. */
export interface Token {
  text: string;
  /** Characters in the whole text it stands for, with the space after it. */
  from: number;
  to: number;
  row: number;
  /** Left edge, from the row's left edge. */
  x: number;
  /** Without the space after it. */
  width: number;
  rtl: boolean;
}

export interface Row {
  width: number;
  /** Its first and last token. */
  first: number;
  last: number;
}

export interface Setting {
  tokens: Token[];
  rows: Row[];
  /** Of the widest row. */
  width: number;
  /** The text as a whole runs from the right. */
  rtl: boolean;
  /** Something was left out at the end. */
  cut: boolean;
}

export type Measure = (text: string) => number;

/** Scripts written without spaces. */
const SPACELESS = /[\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}\p{Script=Thai}\p{Script=Lao}\p{Script=Khmer}\p{Script=Myanmar}]/u;
/** Never at the start of a line: closing brackets, full stops, small kana, marks that lengthen or repeat. */
const NOT_FIRST = /^[\p{Pe}\p{Pf}、。，．,.!?！？：；:;・…‥ー々〻ゝゞヽヾ゛゜％%ぁぃぅぇぉっゃゅょゎァィゥェォッャュョヮヵヶ～〜”’]/u;
/** Never at the end of a line: opening brackets. */
const NOT_LAST = /[\p{Ps}\p{Pi}“‘]$/u;
const STRONG = /[\p{L}\p{N}]/u;
const FROM_RIGHT = /[\p{Script=Hebrew}\p{Script=Arabic}\p{Script=Syriac}\p{Script=Thaana}\p{Script=Nko}\p{Script=Adlam}]/u;

let words: Intl.Segmenter | null | undefined;
let letters: Intl.Segmenter | null | undefined;
function segmenter(granularity: "word" | "grapheme"): Intl.Segmenter | null {
  const make = () => (typeof Intl !== "undefined" && typeof Intl.Segmenter === "function" ? new Intl.Segmenter(undefined, { granularity }) : null);
  if (granularity === "word") return (words ??= make());
  return (letters ??= make());
}

/** What a person sees as single characters. */
export function graphemes(text: string): string[] {
  const s = segmenter("grapheme");
  return s ? Array.from(s.segment(text), (g) => g.segment) : [...text];
}

/** Whether the text (its first letter) runs from the right. Null: it has no letters. */
export function runsFromRight(text: string): boolean | null {
  for (const c of text) {
    if (FROM_RIGHT.test(c)) return true;
    if (/\p{L}/u.test(c)) return false;
  }
  return null;
}

/** Text in pieces between which a line may break; joined they are the text again. */
export function breakable(text: string): string[] {
  const out: string[] = [];
  for (const [chunk] of text.matchAll(/\s*\S+\s*/gu)) {
    if (!SPACELESS.test(chunk)) {
      // After a hyphen between letters is a place to break, too.
      let from = 0;
      for (const { index } of chunk.matchAll(/(?<=\p{L}{2}[-‐–—])(?=\p{L}{2})/gu)) {
        out.push(chunk.slice(from, index));
        from = index;
      }
      out.push(chunk.slice(from));
      continue;
    }
    const s = segmenter("word");
    const parts = s ? Array.from(s.segment(chunk), (w) => w.segment) : graphemes(chunk);
    let held = "";
    let fresh = true;
    for (const part of parts) {
      const last = out[out.length - 1];
      if (!held && !fresh && last !== undefined && (NOT_FIRST.test(part) || !part.trim())) out[out.length - 1] = last + part;
      else if (NOT_LAST.test(part)) held += part;
      else {
        out.push(held + part);
        held = "";
      }
      fresh = false;
    }
    if (held) out.push(held);
  }
  return out;
}

interface Unit {
  text: string;
  from: number;
  /** With and without the space after it. */
  full: number;
  width: number;
  /** The next one starts a new line in any case. */
  end: boolean;
}

function unitsOf(text: string, max: number, measure: Measure): Unit[] {
  const units: Unit[] = [];
  let start = 0;
  for (const line of text.split("\n")) {
    let at = start;
    const before = units.length;
    for (const piece of breakable(line)) {
      const bare = piece.trimEnd();
      const width = measure(bare);
      if (width <= max) {
        units.push({ text: piece, from: at, full: piece === bare ? width : measure(piece), width, end: false });
        at += piece.length;
        continue;
      }
      // Longer than a whole line: cut between characters.
      let part = "";
      for (const g of graphemes(piece)) {
        if (part && measure(part + g) > max) {
          const w = measure(part);
          units.push({ text: part, from: at, full: w, width: w, end: false });
          at += part.length;
          part = "";
        }
        part += g;
      }
      if (part) {
        units.push({ text: part, from: at, full: measure(part), width: measure(part.trimEnd()), end: false });
        at += part.length;
      }
    }
    if (units.length > before) units[units.length - 1].end = true;
    start += line.length + 1;
  }
  return units;
}

/** First units of the rows when no row may be wider than `max`. */
function wrap(units: Unit[], max: number): number[] {
  const starts: number[] = [];
  let used = 0;
  for (let i = 0; i < units.length; i += 1) {
    const u = units[i];
    if (i === 0 || units[i - 1].end || used + u.width > max + 0.01) {
      starts.push(i);
      used = 0;
    }
    used += u.full;
  }
  return starts;
}

/**
 * Sets a text in rows of at most `max` (the unit of `measure`), `most` of them. Rows are as even as they can be without
 * needing more of them.
 */
export function setText(text: string, max: number, most: number, measure: Measure): Setting {
  const clean = text.replace(/[^\S\n]+/gu, (space) => (space.length > 1 ? " ".repeat(space.length) : " "));
  let units = unitsOf(clean, Math.max(1, max), measure);
  let starts = wrap(units, max);
  let cut = false;
  if (starts.length > most) {
    cut = true;
    const last = starts[most - 1];
    units = units.slice(0, starts[most]);
    // Take from the end until the dots fit.
    for (;;) {
      const tail = units[units.length - 1];
      const bare = `${tail.text.trimEnd().replace(/[\p{P}\s]+$/u, "")}…`;
      const width = measure(bare);
      const before = units.slice(last, -1).reduce((sum, u) => sum + u.full, 0);
      if (before + width <= max || units.length - 1 <= last) {
        let short = bare;
        const list = graphemes(tail.text.trimEnd());
        while (before + measure(short) > max && list.length > 1) {
          list.pop();
          short = `${list.join("")}…`;
        }
        const w = measure(short);
        units[units.length - 1] = { ...tail, text: short, full: w, width: w, end: true };
        break;
      }
      units.pop();
    }
    starts = wrap(units, max);
  }
  if (starts.length > 1) {
    let low = 0;
    let high = max;
    for (let i = 0; i < 12; i += 1) {
      const middle = (low + high) / 2;
      const widest = units.some((u) => u.width > middle);
      if (!widest && wrap(units, middle).length <= starts.length) high = middle;
      else low = middle;
    }
    starts = wrap(units, high);
  }
  return order(units, starts, runsFromRight(clean) ?? false, cut);
}

/** Places the words of each row: a simplified form of the Unicode rules, by word instead of by character. */
function order(units: Unit[], starts: number[], rtl: boolean, cut: boolean): Setting {
  const tokens: Token[] = [];
  const rows: Row[] = [];
  let widest = 0;
  for (let r = 0; r < starts.length; r += 1) {
    const first = starts[r];
    const last = (starts[r + 1] ?? units.length) - 1;
    let direction = rtl;
    const own: { unit: Unit; rtl: boolean }[] = [];
    for (let i = first; i <= last; i += 1) {
      if (STRONG.test(units[i].text)) direction = runsFromRight(units[i].text) ?? direction;
      own.push({ unit: units[i], rtl: direction });
    }
    // The space at the end of a row takes no room.
    const lengths = own.map(({ unit }, i) => (i === own.length - 1 ? unit.width : unit.full));
    const total = lengths.reduce((a, b) => a + b, 0);
    let at = 0;
    for (let i = 0; i < own.length; ) {
      let j = i;
      let run = 0;
      while (j < own.length && own[j].rtl === own[i].rtl) run += lengths[j++];
      // The run's place in reading order, then its words in their own.
      let inside = 0;
      // The space after a run belongs on the side where the text goes on.
      const space = own[i].rtl === rtl ? 0 : lengths[j - 1] - own[j - 1].unit.width;
      const startsAt = (rtl ? total - at - run : at) + (rtl ? space : -space);
      for (let k = i; k < j; k += 1) {
        const { unit } = own[k];
        const x = own[k].rtl ? startsAt + run - inside - unit.width : startsAt + inside;
        tokens.push({ text: unit.text, from: unit.from, to: unit.from + unit.text.length, row: r, x, width: unit.width, rtl: own[k].rtl });
        inside += lengths[k];
      }
      at += run;
      i = j;
    }
    rows.push({ width: total, first: tokens.length - own.length, last: tokens.length - 1 });
    widest = Math.max(widest, total);
  }
  return { tokens, rows, width: widest, rtl, cut };
}

/** A stretch of the text that lights up as one: where it stands. */
export interface Piece {
  token: number;
  row: number;
  /** From the row's left edge. */
  x: number;
  width: number;
  rtl: boolean;
}

/** Where stretches of the text (character ranges, in order) stand. A stretch over several words gives several pieces. */
export function piecesOf(setting: Setting, ranges: readonly { from: number; to: number }[], measure: Measure): Piece[][] {
  let first = 0;
  return ranges.map(({ from, to }) => {
    const out: Piece[] = [];
    while (first < setting.tokens.length && setting.tokens[first].to <= from) first += 1;
    for (let i = first; i < setting.tokens.length && setting.tokens[i].from < to; i += 1) {
      const t = setting.tokens[i];
      const bare = t.text.trimEnd();
      const a = Math.max(0, from - t.from);
      const b = Math.min(bare.length, to - t.from);
      if (b <= a) continue;
      const before = a === 0 ? 0 : measure(bare.slice(0, a));
      const until = b >= bare.length ? t.width : measure(bare.slice(0, b));
      out.push({ token: i, row: t.row, x: t.rtl ? t.x + t.width - until : t.x + before, width: Math.max(0, until - before), rtl: t.rtl });
    }
    return out;
  });
}
