import type { EqBand, EqBandType, EqChain, TrackEq } from "@/lib/api/types";

/**
 * The equalizer model (Phase 32). Bands are Web Audio BiquadFilterNodes, so the types and their behaviour are the
 * browser's: shelves have a fixed slope (Q 0.71), low and high pass take Q as a plain quality factor, notches have no
 * gain. The response math below is the Web Audio specification's (the Audio EQ Cookbook), so the curve the editor
 * draws is the one the engine plays. Shared with Sonara Desktop: no `next/*` imports.
 */

export const MAX_BANDS = 16;
export const GAIN_LIMIT_DB = 24;
export const PREAMP_MIN_DB = -24;
export const PREAMP_MAX_DB = 12;
export const FREQ_MIN_HZ = 20;
export const FREQ_MAX_HZ = 20_000;
export const Q_MIN = 0.1;
export const Q_MAX = 20;
/** The slope browsers give every shelf (S = 1). */
export const SHELF_Q = Math.SQRT1_2;
export const DEFAULT_SAMPLE_RATE = 48_000;

export const BAND_TYPES: { value: EqBandType; label: string }[] = [
  { value: "peaking", label: "Peak" },
  { value: "lowshelf", label: "Low shelf" },
  { value: "highshelf", label: "High shelf" },
  { value: "lowpass", label: "Low pass" },
  { value: "highpass", label: "High pass" },
  { value: "notch", label: "Notch" },
];

export const bandTypeLabel = (type: EqBandType) => BAND_TYPES.find((t) => t.value === type)?.label ?? type;
/** Peaks and shelves have a gain; pass filters and notches don't. */
export const hasGain = (type: EqBandType) => type === "peaking" || type === "lowshelf" || type === "highshelf";
/** Everything but shelves has an adjustable Q. */
export const hasQ = (type: EqBandType) => type !== "lowshelf" && type !== "highshelf";

export interface EqSettings extends EqChain {
  /** Off bypasses every equalizer (songs' own too): the A/B comparison. */
  enabled: boolean;
  /** Lower the level by the curve's highest boost so the EQ can't push anything over 0 dB. */
  auto_gain: boolean;
}

const clamp = (v: number, min: number, max: number) => Math.min(max, Math.max(min, v));
const num = (v: unknown): v is number => typeof v === "number" && Number.isFinite(v);
const round = (v: number, digits: number) => Math.round(v * 10 ** digits) / 10 ** digits;
const TYPES = new Set<string>(BAND_TYPES.map((t) => t.value));

export function dbToGain(db: number): number {
  return 10 ** (db / 20);
}

/** A band with every value inside its range (rounded like the server stores them). */
export function normalizeBand(band: EqBand): EqBand {
  return {
    type: band.type,
    freq: round(clamp(band.freq, FREQ_MIN_HZ, FREQ_MAX_HZ), 1),
    gain: round(clamp(band.gain, -GAIN_LIMIT_DB, GAIN_LIMIT_DB), 2),
    q: round(clamp(band.q, Q_MIN, Q_MAX), 3),
    enabled: band.enabled,
  };
}

/** A band from untrusted data (stored preferences, an imported file), or null when it isn't one. */
export function readBand(raw: unknown): EqBand | null {
  if (!raw || typeof raw !== "object") return null;
  const b = raw as Record<string, unknown>;
  if (typeof b.type !== "string" || !TYPES.has(b.type) || !num(b.freq)) return null;
  return normalizeBand({
    type: b.type as EqBandType,
    freq: b.freq,
    gain: num(b.gain) ? b.gain : 0,
    q: num(b.q) ? b.q : b.type === "lowshelf" || b.type === "highshelf" ? SHELF_Q : 0.71,
    enabled: typeof b.enabled === "boolean" ? b.enabled : true,
  });
}

export function readChain(raw: unknown): EqChain | null {
  if (!raw || typeof raw !== "object") return null;
  const c = raw as Record<string, unknown>;
  if (!Array.isArray(c.bands) || c.bands.length > MAX_BANDS) return null;
  const bands = c.bands.map(readBand);
  if (bands.some((b) => b === null)) return null;
  return { bands: bands as EqBand[], preamp_db: num(c.preamp_db) ? round(clamp(c.preamp_db, PREAMP_MIN_DB, PREAMP_MAX_DB), 2) : 0 };
}

// ---------------------------------------------------------------------------
// The 10-band graphic EQ ("Graphic" view): the same model with a fixed layout

export const GRAPHIC_FREQS = [32, 64, 125, 250, 500, 1000, 2000, 4000, 8000, 16000] as const;
export const GRAPHIC_RANGE_DB = 12;
export const GRAPHIC_Q = 1.1;

/** The graphic EQ's bands: a low shelf, eight peaks and a high shelf. */
export function graphicBands(gains: readonly number[]): EqBand[] {
  return GRAPHIC_FREQS.map((freq, i) => {
    const type: EqBandType = i === 0 ? "lowshelf" : i === GRAPHIC_FREQS.length - 1 ? "highshelf" : "peaking";
    return { type, freq, gain: clamp(gains[i] ?? 0, -GRAPHIC_RANGE_DB, GRAPHIC_RANGE_DB), q: type === "peaking" ? GRAPHIC_Q : round(SHELF_Q, 3), enabled: true };
  });
}

/** The ten gains when these bands are the graphic layout (types, frequencies, Q, all on, gains within ±12 dB), else null. */
export function graphicGains(bands: readonly EqBand[]): number[] | null {
  if (bands.length !== GRAPHIC_FREQS.length) return null;
  const layout = graphicBands([]);
  const fits = bands.every((b, i) => {
    const l = layout[i];
    return b.type === l.type && b.freq === l.freq && b.enabled && Math.abs(b.gain) <= GRAPHIC_RANGE_DB && (b.type !== "peaking" || Math.abs(b.q - GRAPHIC_Q) < 1e-6);
  });
  return fits ? bands.map((b) => b.gain) : null;
}

export const isGraphicLayout = (bands: readonly EqBand[]) => graphicGains(bands) !== null;

export const DEFAULT_EQ: EqSettings = { enabled: true, auto_gain: false, preamp_db: 0, bands: graphicBands([]) };

/** `preferences.playback.eq`, or null when it's missing or not valid. */
export function readEqSettings(raw: unknown): EqSettings | null {
  const chain = readChain(raw);
  if (!chain) return null;
  const r = raw as Record<string, unknown>;
  return { ...chain, enabled: typeof r.enabled === "boolean" ? r.enabled : true, auto_gain: r.auto_gain === true };
}

/** A new band for the parametric editor: a peak at the widest gap between the existing bands. */
export function newBand(bands: readonly EqBand[]): EqBand {
  const freqs = [FREQ_MIN_HZ, ...bands.map((b) => b.freq).sort((a, b) => a - b), FREQ_MAX_HZ].map(Math.log);
  let best = { gap: -1, at: Math.log(1000) };
  for (let i = 1; i < freqs.length; i += 1) {
    const gap = freqs[i] - freqs[i - 1];
    if (gap > best.gap) best = { gap, at: (freqs[i] + freqs[i - 1]) / 2 };
  }
  return { type: "peaking", freq: Math.round(Math.exp(best.at)), gain: 0, q: 1, enabled: true };
}

const DEFAULT_Q: Record<EqBandType, number> = { peaking: 1, notch: 4, lowpass: 0.707, highpass: 0.707, lowshelf: 0.707, highshelf: 0.707 };
const Q_FAMILY: Record<EqBandType, string> = { peaking: "bell", notch: "bell", lowpass: "pass", highpass: "pass", lowshelf: "shelf", highshelf: "shelf" };

/** A band changed to another type keeps its frequency (and its Q and gain where they mean the same); the rest starts from the type's usual values. */
export function withType(band: EqBand, type: EqBandType): EqBand {
  const q = Q_FAMILY[type] === Q_FAMILY[band.type] ? band.q : DEFAULT_Q[type];
  return { ...band, type, q, gain: hasGain(type) ? band.gain : 0 };
}

// ---------------------------------------------------------------------------
// Response (the Web Audio specification's biquad formulas)

interface Coefficients {
  b0: number;
  b1: number;
  b2: number;
  a0: number;
  a1: number;
  a2: number;
}

function coefficients(band: EqBand, sampleRate: number): Coefficients {
  const f0 = Math.min(band.freq, (sampleRate / 2) * 0.999);
  const w0 = (2 * Math.PI * f0) / sampleRate;
  const cos = Math.cos(w0);
  const sin = Math.sin(w0);
  const A = 10 ** (band.gain / 40);
  const q = clamp(band.q, Q_MIN, Q_MAX);
  switch (band.type) {
    case "peaking": {
      const alpha = sin / (2 * q);
      return { b0: 1 + alpha * A, b1: -2 * cos, b2: 1 - alpha * A, a0: 1 + alpha / A, a1: -2 * cos, a2: 1 - alpha / A };
    }
    case "lowpass": {
      // Web Audio takes the pass filters' Q in dB; the engine sends 20·log10(q), which comes back to q here.
      const alpha = sin / (2 * q);
      return { b0: (1 - cos) / 2, b1: 1 - cos, b2: (1 - cos) / 2, a0: 1 + alpha, a1: -2 * cos, a2: 1 - alpha };
    }
    case "highpass": {
      const alpha = sin / (2 * q);
      return { b0: (1 + cos) / 2, b1: -(1 + cos), b2: (1 + cos) / 2, a0: 1 + alpha, a1: -2 * cos, a2: 1 - alpha };
    }
    case "notch": {
      const alpha = sin / (2 * q);
      return { b0: 1, b1: -2 * cos, b2: 1, a0: 1 + alpha, a1: -2 * cos, a2: 1 - alpha };
    }
    case "lowshelf":
    case "highshelf": {
      // S = 1: the fixed slope of browser shelves, whatever Q the band keeps.
      const alpha = (sin / 2) * Math.SQRT2;
      const k = 2 * alpha * Math.sqrt(A);
      if (band.type === "lowshelf") {
        return {
          b0: A * (A + 1 - (A - 1) * cos + k),
          b1: 2 * A * (A - 1 - (A + 1) * cos),
          b2: A * (A + 1 - (A - 1) * cos - k),
          a0: A + 1 + (A - 1) * cos + k,
          a1: -2 * (A - 1 + (A + 1) * cos),
          a2: A + 1 + (A - 1) * cos - k,
        };
      }
      return {
        b0: A * (A + 1 + (A - 1) * cos + k),
        b1: -2 * A * (A - 1 + (A + 1) * cos),
        b2: A * (A + 1 + (A - 1) * cos - k),
        a0: A + 1 - (A - 1) * cos + k,
        a1: 2 * (A - 1 - (A + 1) * cos),
        a2: A + 1 - (A - 1) * cos - k,
      };
    }
  }
}

const FLOOR_DB = -120;

/** One band's gain in dB at `freq`. */
export function bandResponseDb(band: EqBand, freq: number, sampleRate = DEFAULT_SAMPLE_RATE): number {
  const { b0, b1, b2, a0, a1, a2 } = coefficients(band, sampleRate);
  const w = (2 * Math.PI * Math.min(freq, sampleRate / 2)) / sampleRate;
  const c1 = Math.cos(w);
  const s1 = Math.sin(w);
  const c2 = Math.cos(2 * w);
  const s2 = Math.sin(2 * w);
  const num2 = (b0 + b1 * c1 + b2 * c2) ** 2 + (b1 * s1 + b2 * s2) ** 2;
  const den2 = (a0 + a1 * c1 + a2 * c2) ** 2 + (a1 * s1 + a2 * s2) ** 2;
  if (den2 === 0) return 0;
  const magnitude = Math.sqrt(num2 / den2);
  return magnitude > 0 ? Math.max(FLOOR_DB, 20 * Math.log10(magnitude)) : FLOOR_DB;
}

/** The chains' combined gain in dB at `freq` (enabled bands and preamps). */
export function responseDb(chains: readonly (EqChain | null)[], freq: number, sampleRate = DEFAULT_SAMPLE_RATE): number {
  let db = 0;
  for (const chain of chains) {
    if (!chain) continue;
    db += chain.preamp_db;
    for (const band of chain.bands) if (band.enabled) db += bandResponseDb(band, freq, sampleRate);
  }
  return Math.max(FLOOR_DB, db);
}

/** `count` log-spaced frequencies from 20 Hz to 20 kHz. */
export function logFrequencies(count: number, min = FREQ_MIN_HZ, max = FREQ_MAX_HZ): number[] {
  return Array.from({ length: count }, (_, i) => min * (max / min) ** (i / (count - 1)));
}

export function responseCurve(chains: readonly (EqChain | null)[], sampleRate = DEFAULT_SAMPLE_RATE, points = 240): { freq: number; db: number }[] {
  return logFrequencies(points).map((freq) => ({ freq, db: responseDb(chains, freq, sampleRate) }));
}

/** The highest level the chains reach anywhere from 20 Hz to 20 kHz, in dB (preamps included). */
export function peakDb(chains: readonly (EqChain | null)[], sampleRate = DEFAULT_SAMPLE_RATE): number {
  const freqs = logFrequencies(200);
  for (const chain of chains) for (const band of chain?.bands ?? []) if (band.enabled) freqs.push(band.freq);
  let peak = -Infinity;
  for (const freq of freqs) peak = Math.max(peak, responseDb(chains, freq, sampleRate));
  return peak;
}

/** Auto gain: how far to lower the level (≤ 0 dB) so the chains never go over 0 dB. */
export function autoGainDb(chains: readonly (EqChain | null)[], sampleRate = DEFAULT_SAMPLE_RATE): number {
  const peak = peakDb(chains, sampleRate);
  return peak > 0 ? -round(peak, 2) : 0;
}

// ---------------------------------------------------------------------------
// What a deck plays

export type DeckEqMode = "bypass" | "default" | "replace" | "layer";

export interface DeckEqPlan {
  mode: DeckEqMode;
  /** The default EQ's chain on this deck (null: not used). */
  defaultChain: EqChain | null;
  /** The song's own chain (null: none). */
  songChain: EqChain | null;
  /** Auto gain's reduction in dB (0 when off). */
  trimDb: number;
}

/** Which chains a deck plays for its song: the default EQ, the song's own instead of it, or both in series. */
export function planDeckEq(settings: EqSettings, song: Pick<TrackEq, "mode" | "bands" | "preamp_db"> | null | undefined, sampleRate = DEFAULT_SAMPLE_RATE): DeckEqPlan {
  if (!settings.enabled) return { mode: "bypass", defaultChain: null, songChain: null, trimDb: 0 };
  const base: EqChain = { bands: settings.bands, preamp_db: settings.preamp_db };
  const own: EqChain | null = song ? { bands: song.bands, preamp_db: song.preamp_db } : null;
  const mode: DeckEqMode = !song ? "default" : song.mode === "replace" ? "replace" : "layer";
  const defaultChain = mode === "replace" ? null : base;
  const songChain = own;
  const trimDb = settings.auto_gain ? autoGainDb([defaultChain, songChain], sampleRate) : 0;
  return { mode, defaultChain, songChain, trimDb };
}

/** BiquadFilterNode values for a band (pass filters take Q in dB; frequencies stay below Nyquist). */
export function biquadParams(band: EqBand, sampleRate: number): { type: BiquadFilterType; frequency: number; Q: number; gain: number } {
  const frequency = Math.min(band.freq, (sampleRate / 2) * 0.999);
  const q = clamp(band.q, Q_MIN, Q_MAX);
  if (band.type === "lowpass" || band.type === "highpass") return { type: band.type, frequency, Q: 20 * Math.log10(q), gain: 0 };
  if (band.type === "lowshelf" || band.type === "highshelf") return { type: band.type, frequency, Q: 1, gain: band.gain };
  if (band.type === "notch") return { type: "notch", frequency, Q: q, gain: 0 };
  return { type: "peaking", frequency, Q: q, gain: band.gain };
}

// ---------------------------------------------------------------------------
// Import and export: Sonara's JSON and Equalizer APO / AutoEq "Parametric" text

export interface EqImport {
  chain: EqChain;
  name: string | null;
  /** Lines (or bands) that couldn't be read and were left out. */
  problems: { line: number; message: string }[];
  /** Imported, but changed to what browsers can play. */
  notes: { line: number; message: string }[];
}

export const EQ_FILE_FORMAT = "sonara-eq";

export function toEqFile(chain: EqChain, name: string | null): string {
  return `${JSON.stringify({ format: EQ_FILE_FORMAT, version: 1, name, preamp_db: chain.preamp_db, bands: chain.bands }, null, 2)}\n`;
}

const fmt = (v: number, digits = 2) => String(round(v, digits));

/** The chain as Equalizer APO text (shelves as LSC/HSC with Q 0.71, pass filters with Q). */
export function toApoText(chain: EqChain): string {
  const code: Record<EqBandType, string> = { peaking: "PK", lowshelf: "LSC", highshelf: "HSC", lowpass: "LPQ", highpass: "HPQ", notch: "NO" };
  const lines = [`Preamp: ${fmt(chain.preamp_db, 1)} dB`];
  chain.bands.forEach((b, i) => {
    const gain = hasGain(b.type) ? ` Gain ${fmt(b.gain, 1)} dB` : "";
    const q = hasQ(b.type) ? b.q : SHELF_Q;
    lines.push(`Filter ${i + 1}: ${b.enabled ? "ON" : "OFF"} ${code[b.type]} Fc ${fmt(b.freq, 1)} Hz${gain} Q ${fmt(q, 2)}`);
  });
  return `${lines.join("\n")}\n`;
}

const NUMBER = String.raw`([+-]?\d+(?:[.,]\d+)?)`;
const toNum = (text: string) => Number(text.replace(",", "."));

function checkBand(band: EqBand, where: string): string | null {
  if (!(band.freq >= FREQ_MIN_HZ && band.freq <= FREQ_MAX_HZ)) return `${where}: frequency ${fmt(band.freq, 1)} Hz is outside 20 Hz to 20 kHz.`;
  if (hasGain(band.type) && !(Math.abs(band.gain) <= GAIN_LIMIT_DB)) return `${where}: gain ${fmt(band.gain, 1)} dB is outside ±${GAIN_LIMIT_DB} dB.`;
  if (hasQ(band.type) && !(band.q >= Q_MIN && band.q <= Q_MAX)) return `${where}: Q ${fmt(band.q)} is outside ${Q_MIN} to ${Q_MAX}.`;
  return null;
}

const APO_TYPES: Record<string, EqBandType> = { PK: "peaking", LSC: "lowshelf", HSC: "highshelf", LP: "lowpass", LPQ: "lowpass", HP: "highpass", HPQ: "highpass", NO: "notch" };
const APO_UNSUPPORTED: Record<string, string> = {
  LS: "low shelves by center frequency (LS) aren’t supported; LSC is",
  HS: "high shelves by center frequency (HS) aren’t supported; HSC is",
  BP: "band-pass filters (BP) aren’t supported",
  AP: "all-pass filters (AP) aren’t supported",
  IIR: "IIR coefficients aren’t supported",
};

/** Reads Equalizer APO / AutoEq "Parametric" text: `Preamp:` and `Filter n: ON PK Fc … Hz Gain … dB Q …` lines. */
export function parseApoText(text: string): EqImport {
  const problems: EqImport["problems"] = [];
  const notes: EqImport["notes"] = [];
  const bands: EqBand[] = [];
  let preamp = 0;
  text.split(/\r?\n/).forEach((raw, index) => {
    const line = index + 1;
    const content = raw.replace(/#.*$/, "").trim();
    if (!content) return;
    const pre = new RegExp(String.raw`^preamp\s*:\s*${NUMBER}\s*db\s*$`, "i").exec(content);
    if (pre) {
      preamp += toNum(pre[1]);
      return;
    }
    const filter = /^filter\s*\d*\s*:\s*(on|off)\s+([a-z]+)((?:\s+\d+\s*db)?)\b(.*)$/i.exec(content);
    if (!filter) {
      const command = /^([a-z]+)\s*:/i.exec(content)?.[1];
      problems.push({ line, message: command ? `Line ${line}: only Preamp and Filter lines can be imported (this is “${command}”).` : `Line ${line}: this isn’t a Preamp or Filter line.` });
      return;
    }
    const [, state, rawCode, slope, rest] = filter;
    const code = rawCode.toUpperCase();
    const label = `Line ${line}`;
    if (slope.trim()) {
      problems.push({ line, message: `${label}: fixed-slope shelves (${code}${slope.replace(/\s+/g, " ")}) aren’t supported; use LSC or HSC.` });
      return;
    }
    const type = APO_TYPES[code];
    if (!type) {
      problems.push({ line, message: `${label}: ${APO_UNSUPPORTED[code] ?? `the filter type “${code}” isn’t supported`}.` });
      return;
    }
    const fc = new RegExp(String.raw`\bfc\s+${NUMBER}\s*(khz|hz)?`, "i").exec(rest);
    const gain = new RegExp(String.raw`\bgain\s+${NUMBER}\s*(db)?`, "i").exec(rest);
    const q = new RegExp(String.raw`\bq\s+${NUMBER}`, "i").exec(rest);
    const bw = new RegExp(String.raw`\bbw\s+oct\s+${NUMBER}`, "i").exec(rest);
    if (!fc) {
      problems.push({ line, message: `${label}: the filter has no frequency (Fc).` });
      return;
    }
    const freq = toNum(fc[1]) * (fc[2]?.toLowerCase() === "khz" ? 1000 : 1);
    let quality: number | null = q ? toNum(q[1]) : null;
    if (quality === null && bw) {
      const n = 2 ** toNum(bw[1]);
      quality = Math.sqrt(n) / (n - 1);
    }
    if (type === "peaking" && !gain) {
      problems.push({ line, message: `${label}: a peak filter needs a gain.` });
      return;
    }
    if ((type === "lowshelf" || type === "highshelf") && !gain) {
      problems.push({ line, message: `${label}: a shelf needs a gain.` });
      return;
    }
    if ((type === "peaking" || type === "notch") && quality === null) {
      problems.push({ line, message: `${label}: ${type === "peaking" ? "a peak filter" : "a notch"} needs a Q or a bandwidth (BW Oct).` });
      return;
    }
    if (type === "lowshelf" || type === "highshelf") {
      if (quality !== null && Math.abs(quality - SHELF_Q) > 0.05) notes.push({ line, message: `${label}: browsers give shelves a fixed slope (Q 0.71), so its Q ${fmt(quality)} isn’t used.` });
      quality = SHELF_Q;
    }
    const band: EqBand = { type, freq, gain: gain && hasGain(type) ? toNum(gain[1]) : 0, q: quality ?? SHELF_Q, enabled: state.toLowerCase() === "on" };
    const problem = checkBand(band, label);
    if (problem) {
      problems.push({ line, message: problem });
      return;
    }
    if (bands.length >= MAX_BANDS) {
      problems.push({ line, message: `${label}: Sonara keeps up to ${MAX_BANDS} bands, so this filter was left out.` });
      return;
    }
    bands.push(normalizeBand(band));
  });
  if (preamp < PREAMP_MIN_DB || preamp > PREAMP_MAX_DB) {
    problems.push({ line: 0, message: `The preamp ${fmt(preamp, 1)} dB is outside ${PREAMP_MIN_DB} to +${PREAMP_MAX_DB} dB, so it was set to the nearest limit.` });
    preamp = clamp(preamp, PREAMP_MIN_DB, PREAMP_MAX_DB);
  }
  return { chain: { bands, preamp_db: round(preamp, 2) }, name: null, problems, notes };
}

/** Reads a file exported from Sonara (`format: "sonara-eq"`), or any JSON object with `bands`. */
export function parseEqFile(text: string): EqImport {
  let data: unknown;
  try {
    data = JSON.parse(text);
  } catch {
    return { chain: { bands: [], preamp_db: 0 }, name: null, problems: [{ line: 0, message: "This isn’t valid JSON." }], notes: [] };
  }
  const d = (data ?? {}) as Record<string, unknown>;
  if (typeof data !== "object" || Array.isArray(data) || !Array.isArray(d.bands)) {
    return { chain: { bands: [], preamp_db: 0 }, name: null, problems: [{ line: 0, message: "This JSON has no “bands” list, so it isn’t an equalizer file." }], notes: [] };
  }
  const problems: EqImport["problems"] = [];
  const bands: EqBand[] = [];
  (d.bands as unknown[]).forEach((raw, i) => {
    const where = `Band ${i + 1}`;
    const b = (raw ?? {}) as Record<string, unknown>;
    if (typeof b.type !== "string" || !TYPES.has(b.type)) {
      problems.push({ line: i + 1, message: `${where}: the type “${String(b.type)}” isn’t one Sonara knows.` });
      return;
    }
    if (!num(b.freq)) {
      problems.push({ line: i + 1, message: `${where}: the frequency is missing.` });
      return;
    }
    const band: EqBand = {
      type: b.type as EqBandType,
      freq: b.freq,
      gain: num(b.gain) ? b.gain : 0,
      q: num(b.q) ? b.q : SHELF_Q,
      enabled: typeof b.enabled === "boolean" ? b.enabled : true,
    };
    const problem = checkBand(band, where);
    if (problem) problems.push({ line: i + 1, message: problem });
    else if (bands.length >= MAX_BANDS) problems.push({ line: i + 1, message: `${where}: Sonara keeps up to ${MAX_BANDS} bands, so this band was left out.` });
    else bands.push(normalizeBand(band));
  });
  let preamp = num(d.preamp_db) ? d.preamp_db : 0;
  if (preamp < PREAMP_MIN_DB || preamp > PREAMP_MAX_DB) {
    problems.push({ line: 0, message: `The preamp ${fmt(preamp, 1)} dB is outside ${PREAMP_MIN_DB} to +${PREAMP_MAX_DB} dB, so it was set to the nearest limit.` });
    preamp = clamp(preamp, PREAMP_MIN_DB, PREAMP_MAX_DB);
  }
  const name = typeof d.name === "string" && d.name.trim() ? d.name.trim().slice(0, 60) : null;
  return { chain: { bands, preamp_db: round(preamp, 2) }, name, problems, notes: [] };
}

/** JSON (Sonara's export) or Equalizer APO text, whichever the text is. */
export function parseEqImport(text: string): EqImport {
  return text.trimStart().startsWith("{") ? parseEqFile(text) : parseApoText(text);
}

/** Two chains with the same bands and preamp. */
export function sameChain(a: EqChain, b: EqChain): boolean {
  if (a.bands.length !== b.bands.length || Math.abs(a.preamp_db - b.preamp_db) > 1e-6) return false;
  return a.bands.every((x, i) => {
    const y = b.bands[i];
    return x.type === y.type && x.enabled === y.enabled && Math.abs(x.freq - y.freq) < 1e-6 && Math.abs(x.gain - y.gain) < 1e-6 && Math.abs(x.q - y.q) < 1e-6;
  });
}

/** "1 kHz", "250 Hz", "12.5 kHz". */
export function formatFreq(hz: number): string {
  if (hz >= 1000) {
    const k = hz / 1000;
    return `${k >= 10 ? round(k, 1) : round(k, 2)} kHz`;
  }
  return `${Math.round(hz)} Hz`;
}

/** "+3.5 dB", "−2 dB", "0 dB". */
export function formatDb(db: number, digits = 1): string {
  const v = round(db, digits);
  if (v === 0) return "0 dB";
  return `${v > 0 ? "+" : "−"}${Math.abs(v)} dB`;
}
