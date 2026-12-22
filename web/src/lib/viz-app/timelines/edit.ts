/**
 * Sonara Visualizer (Phase 44): changing a timeline's document. Pure functions over the engine's `TimelineDocument`
 * (`scene/timeline.ts`): markers, proposals from the stored analysis, tracks and their keys, snapping to beats, moving
 * everything at once. Every function returns a new document (the same one when nothing changes) and keeps the engine's
 * limits, so what the editor holds is always something the server takes.
 * Not desktop-synced; no `next/*` imports; nothing of the engine but types and the list of limits.
 */
import type { Marker, TimelineDocument, TimelineKey, TimelineTrack } from "@/lib/visualizer/scene/types";

/** The engine's limits for timelines (`scene/limits.ts`, also in the server's catalog). */
export const TIMELINE_LIMITS = { tracks: 24, keys: 2000, markers: 200, label: 60, name: 100, bytes: 262_144 } as const;

/** What a track can move besides a parameter of the preset. */
export const CHOICE_TARGETS = ["preset", "palette", "transition"] as const;
export type ChoiceTarget = (typeof CHOICE_TARGETS)[number];

export const isChoiceTarget = (target: string): target is ChoiceTarget => (CHOICE_TARGETS as readonly string[]).includes(target);

/** Seconds with at most three decimals, as the engine keeps them. */
export const round = (seconds: number) => Math.round(seconds * 1000) / 1000;

/** The length the document works with: its recording's, else a day (the engine's own bound). */
export function lengthOf(doc: Pick<TimelineDocument, "recording">, fallback = 0): number {
  const d = doc.recording.duration > 0 ? doc.recording.duration : fallback;
  return d > 0 ? d : 86_400;
}

export function clampTime(seconds: number, length: number): number {
  if (!Number.isFinite(seconds)) return 0;
  return round(Math.max(0, Math.min(length, seconds)));
}

export function emptyTimeline(name: string, recording: Partial<TimelineDocument["recording"]> = {}): TimelineDocument {
  return {
    format: "sonara.visualizer.timeline",
    version: 1,
    meta: { name: name.slice(0, TIMELINE_LIMITS.name) || "Untitled", description: "", author: "", license: "" },
    recording: { title: recording.title ?? "", artist: recording.artist ?? "", duration: recording.duration ?? 0, ...(recording.isrc ? { isrc: recording.isrc } : {}), ...(recording.mbid ? { mbid: recording.mbid } : {}) },
    markers: [],
    tracks: [],
  };
}

export function keyCount(doc: Pick<TimelineDocument, "tracks">): number {
  return doc.tracks.reduce((n, t) => n + t.keys.length, 0);
}

/** An id that isn't taken yet: `<base>`, `<base>-2` … within the engine's id rules. */
export function freeId(taken: Iterable<string>, base: string): string {
  const used = new Set(taken);
  const stem = base.toLowerCase().replace(/[^a-z0-9_-]+/g, "-").replace(/^[^a-z]+/, "").slice(0, 32) || "item";
  if (!used.has(stem)) return stem;
  for (let i = 2; ; i += 1) if (!used.has(`${stem}-${i}`)) return `${stem}-${i}`;
}

// --- markers --------------------------------------------------------------------------------------------------------------

export interface MarkerInput {
  time: number;
  end?: number | null;
  kind: string;
  label: string;
}

const sortMarkers = (markers: Marker[]) => [...markers].sort((a, b) => a.time - b.time || a.id.localeCompare(b.id));

function cleanMarker(input: MarkerInput, length: number): Omit<Marker, "id" | "basis"> {
  const time = clampTime(input.time, length);
  const end = input.end === null || input.end === undefined ? undefined : clampTime(input.end, length);
  return { time, ...(end !== undefined && end > time ? { end } : {}), kind: input.kind, label: input.label.trim().slice(0, TIMELINE_LIMITS.label) };
}

/** A marker of the person's own. Null when there are 200 already. */
export function addMarker(doc: TimelineDocument, input: MarkerInput): { doc: TimelineDocument; id: string } | null {
  if (doc.markers.length >= TIMELINE_LIMITS.markers) return null;
  const id = freeId(
    doc.markers.map((m) => m.id),
    input.kind === "custom" ? "marker" : input.kind,
  );
  const marker: Marker = { id, ...cleanMarker(input, lengthOf(doc)), basis: "person" };
  return { doc: { ...doc, markers: sortMarkers([...doc.markers, marker]) }, id };
}

/** Moved, renamed or given another kind: from then on it's the person's (api-s2 §3). */
export function updateMarker(doc: TimelineDocument, id: string, patch: Partial<MarkerInput>): TimelineDocument {
  const at = doc.markers.findIndex((m) => m.id === id);
  if (at < 0) return doc;
  const old = doc.markers[at];
  const next: Marker = { id, ...cleanMarker({ time: old.time, end: old.end, kind: old.kind, label: old.label, ...patch }, lengthOf(doc)), basis: "person" };
  if (next.time === old.time && next.end === old.end && next.kind === old.kind && next.label === old.label) return doc;
  const markers = [...doc.markers];
  markers[at] = next;
  return { ...doc, markers: sortMarkers(markers) };
}

export function removeMarker(doc: TimelineDocument, id: string): TimelineDocument {
  return doc.markers.some((m) => m.id === id) ? { ...doc, markers: doc.markers.filter((m) => m.id !== id) } : doc;
}

/** A proposal the person wants: kept as an estimate (it says "Estimated" until somebody changes it). */
export function acceptProposals(doc: TimelineDocument, proposals: readonly Marker[]): TimelineDocument {
  const room = TIMELINE_LIMITS.markers - doc.markers.length;
  if (room <= 0 || proposals.length === 0) return doc;
  const ids = doc.markers.map((m) => m.id);
  const taken = new Set(doc.markers.filter((m) => m.basis === "estimated").map((m) => `${m.time}:${m.kind}`));
  const added: Marker[] = [];
  for (const p of proposals) {
    if (added.length >= room) break;
    if (taken.has(`${p.time}:${p.kind}`)) continue; // accepted before
    const id = freeId([...ids, ...added.map((m) => m.id)], p.id || "estimated");
    added.push({ ...cleanMarker({ time: p.time, end: p.end, kind: p.kind, label: p.label }, lengthOf(doc)), id, basis: "estimated" });
  }
  return added.length ? { ...doc, markers: sortMarkers([...doc.markers, ...added]) } : doc;
}

/** Whether a proposal is in the document already (accepted, or a marker of the same kind starts there). */
export function isAccepted(doc: Pick<TimelineDocument, "markers">, proposal: Pick<Marker, "time" | "kind">): boolean {
  return doc.markers.some((m) => Math.abs(m.time - proposal.time) < 0.05 && (m.kind === proposal.kind || m.basis === "estimated"));
}

// --- tracks and keys ------------------------------------------------------------------------------------------------------

/** A new track for a target. Null when there are 24 or the target has one already. */
export function addTrack(doc: TimelineDocument, target: string): { doc: TimelineDocument; id: string } | null {
  if (doc.tracks.length >= TIMELINE_LIMITS.tracks || doc.tracks.some((t) => t.target === target)) return null;
  const id = freeId(
    doc.tracks.map((t) => t.id),
    isChoiceTarget(target) ? target : (target.split(".").at(-1) ?? "track"),
  );
  return { doc: { ...doc, tracks: [...doc.tracks, { id, target, enabled: true, keys: [] }] }, id };
}

function withTrack(doc: TimelineDocument, id: string, change: (track: TimelineTrack) => TimelineTrack): TimelineDocument {
  const at = doc.tracks.findIndex((t) => t.id === id);
  if (at < 0) return doc;
  const next = change(doc.tracks[at]);
  if (next === doc.tracks[at]) return doc;
  const tracks = [...doc.tracks];
  tracks[at] = next;
  return { ...doc, tracks };
}

export function removeTrack(doc: TimelineDocument, id: string): TimelineDocument {
  return doc.tracks.some((t) => t.id === id) ? { ...doc, tracks: doc.tracks.filter((t) => t.id !== id) } : doc;
}

export function setTrackEnabled(doc: TimelineDocument, id: string, enabled: boolean): TimelineDocument {
  return withTrack(doc, id, (t) => (t.enabled === enabled ? t : { ...t, enabled }));
}

/** Another target for a track; its keys stay when they still fit (a choice track takes only text, a number track numbers). */
export function setTrackTarget(doc: TimelineDocument, id: string, target: string): TimelineDocument {
  if (doc.tracks.some((t) => t.target === target && t.id !== id)) return doc;
  return withTrack(doc, id, (t) => {
    if (t.target === target) return t;
    // Numbers stay with another number; a preset, colors or a transition mean something else each.
    const keys = isChoiceTarget(target) || isChoiceTarget(t.target) ? [] : t.keys;
    return { ...t, target, keys };
  });
}

const sortKeys = (keys: TimelineKey[]) => [...keys].sort((a, b) => a.time - b.time);

/** The ease a key gets when nobody says: choices always hold, numbers glide. */
export const defaultEase = (target: string) => (isChoiceTarget(target) ? "hold" : "smoothstep");

/**
 * A key at a time. A key that is there at that time already is replaced (the engine keeps one per time). Null when the
 * document has 2,000 keys.
 */
export function setKey(doc: TimelineDocument, trackId: string, key: TimelineKey): { doc: TimelineDocument; index: number } | null {
  const track = doc.tracks.find((t) => t.id === trackId);
  if (!track) return null;
  const time = clampTime(key.time, lengthOf(doc));
  const replaces = track.keys.findIndex((k) => k.time === time);
  if (replaces < 0 && keyCount(doc) >= TIMELINE_LIMITS.keys) return null;
  const clean: TimelineKey = { time, value: key.value, ease: isChoiceTarget(track.target) ? "hold" : key.ease };
  const keys = sortKeys(replaces < 0 ? [...track.keys, clean] : track.keys.map((k, i) => (i === replaces ? clean : k)));
  const next = withTrack(doc, trackId, (t) => ({ ...t, keys }));
  return { doc: next, index: keys.indexOf(clean) };
}

/** Changes one key (its time, value or ease). A key moved onto another one takes its place. */
export function updateKey(doc: TimelineDocument, trackId: string, index: number, patch: Partial<TimelineKey>): { doc: TimelineDocument; index: number } {
  const track = doc.tracks.find((t) => t.id === trackId);
  const old = track?.keys[index];
  if (!track || !old) return { doc, index };
  const time = patch.time === undefined ? old.time : clampTime(patch.time, lengthOf(doc));
  const next: TimelineKey = { time, value: patch.value ?? old.value, ease: isChoiceTarget(track.target) ? "hold" : (patch.ease ?? old.ease) };
  if (next.time === old.time && next.value === old.value && next.ease === old.ease) return { doc, index };
  const keys = sortKeys([...track.keys.filter((k, i) => i !== index && k.time !== time), next]);
  return { doc: withTrack(doc, trackId, (t) => ({ ...t, keys })), index: keys.indexOf(next) };
}

export function removeKey(doc: TimelineDocument, trackId: string, index: number): TimelineDocument {
  return withTrack(doc, trackId, (t) => (index < 0 || index >= t.keys.length ? t : { ...t, keys: t.keys.filter((_, i) => i !== index) }));
}

// --- everything at once ---------------------------------------------------------------------------------------------------

/**
 * Every marker and key `delta` seconds later (earlier when negative): for a song that starts a little later or earlier
 * than the one the timeline was made for. What would fall before 0 or after the end is held there; keys that land on
 * the same time keep the later one.
 */
export function shiftAll(doc: TimelineDocument, delta: number): TimelineDocument {
  if (!delta || !Number.isFinite(delta)) return doc;
  const length = lengthOf(doc);
  const markers = sortMarkers(
    doc.markers.map(({ end, ...m }) => {
      const time = clampTime(m.time + delta, length);
      const until = end === undefined ? undefined : clampTime(end + delta, length);
      return until !== undefined && until > time ? { ...m, time, end: until } : { ...m, time };
    }),
  );
  const tracks = doc.tracks.map((t) => {
    const keys = new Map<number, TimelineKey>();
    for (const k of t.keys) {
      const time = clampTime(k.time + delta, length);
      keys.set(time, { ...k, time });
    }
    return { ...t, keys: sortKeys([...keys.values()]) };
  });
  return { ...doc, markers, tracks };
}

/** The document for another length of the song: what lies beyond the new end is held at it. */
export function fitLength(doc: TimelineDocument, duration: number): TimelineDocument {
  if (!(duration > 0) || duration === doc.recording.duration) return doc;
  const length = round(duration);
  return {
    ...doc,
    recording: { ...doc.recording, duration: length },
    markers: doc.markers.map(({ end, ...m }) => {
      const time = Math.min(m.time, length);
      const until = end === undefined ? undefined : Math.min(end, length);
      return until !== undefined && until > time ? { ...m, time, end: until } : { ...m, time };
    }),
    tracks: doc.tracks.map((t) => {
      const keys = new Map<number, TimelineKey>();
      for (const k of t.keys) keys.set(Math.min(k.time, length), { ...k, time: Math.min(k.time, length) });
      return { ...t, keys: sortKeys([...keys.values()]) };
    }),
  };
}

// --- snapping -------------------------------------------------------------------------------------------------------------

/** The nearest beat within `tolerance` seconds, or the time as it is. `beats` ascending. */
export function snapToBeat(time: number, beats: readonly number[], tolerance: number): number {
  if (!beats.length || !(tolerance > 0)) return time;
  let lo = 0;
  let hi = beats.length;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (beats[mid] < time) lo = mid + 1;
    else hi = mid;
  }
  let best = time;
  let distance = tolerance;
  for (const i of [lo - 1, lo]) {
    const b = beats[i];
    if (b === undefined) continue;
    const d = Math.abs(b - time);
    if (d <= distance) {
      distance = d;
      best = b;
    }
  }
  return round(best);
}

/** The beat before or after a time (for the arrow keys with snapping on); the time itself when there is none. */
export function nextBeat(time: number, beats: readonly number[], direction: -1 | 1): number {
  if (direction > 0) {
    const b = beats.find((x) => x > time + 0.001);
    return b === undefined ? time : round(b);
  }
  for (let i = beats.length - 1; i >= 0; i -= 1) if (beats[i] < time - 0.001) return round(beats[i]);
  return time;
}

// --- reading --------------------------------------------------------------------------------------------------------------

/** Bytes the document takes as JSON (the server refuses more than 256 KB). */
export function documentBytes(doc: TimelineDocument): number {
  return new TextEncoder().encode(JSON.stringify(doc)).length;
}

/** Whether two documents say the same (for "unsaved changes"). */
export function sameDocument(a: TimelineDocument, b: TimelineDocument): boolean {
  return a === b || JSON.stringify(a) === JSON.stringify(b);
}

/** The value a choice track says at a time: the last key at or before it. */
export function choiceAt(track: Pick<TimelineTrack, "keys">, time: number): string | null {
  let value: string | null = null;
  for (const k of track.keys) {
    if (k.time > time) break;
    if (typeof k.value === "string") value = k.value;
  }
  return value;
}

/** "1:05.20" for 65.2 s; tenths and hundredths only when they're there. */
export function formatTime(seconds: number, digits = 2): string {
  const scale = 10 ** digits;
  const safe = Math.round(Math.max(0, Number.isFinite(seconds) ? seconds : 0) * scale) / scale;
  const minutes = Math.floor(safe / 60);
  const rest = safe - minutes * 60;
  const text = rest.toFixed(digits).replace(/\.0+$|(\.\d*?)0+$/, "$1");
  const [int, frac] = text.split(".");
  return `${minutes}:${int.padStart(2, "0")}${frac ? `.${frac}` : ""}`;
}

/** Reads "1:05.2", "65.2", "1:05" or "0:01:05" as seconds; null when it isn't a time. */
export function parseTime(text: string): number | null {
  const clean = text.trim().replace(",", ".").replace(/\s*s$/, "");
  if (!/^\d+(?::\d{1,2}){0,2}(?:\.\d+)?$/.test(clean)) return null;
  const parts = clean.split(":");
  let seconds = 0;
  for (const part of parts) seconds = seconds * 60 + Number(part);
  if (parts.length > 1 && parts.slice(1).some((p) => Number(p.split(".")[0]) >= 60)) return null;
  return Number.isFinite(seconds) ? round(seconds) : null;
}

/** How a time reads aloud: "1 minute 5.2 seconds". */
export function spokenTime(seconds: number): string {
  const safe = Math.max(0, seconds);
  const minutes = Math.floor(safe / 60);
  const rest = round(safe - minutes * 60);
  const sec = `${Number(rest.toFixed(2))} second${rest === 1 ? "" : "s"}`;
  return minutes ? `${minutes} minute${minutes === 1 ? "" : "s"} ${sec}` : sec;
}

// --- what is selected -----------------------------------------------------------------------------------------------------

/** One entry of the editor: a marker, a key of a track, or a proposal from the stored analysis. */
export type Selection = { kind: "marker"; id: string } | { kind: "key"; track: string; index: number } | { kind: "proposal"; id: string };

export function sameSelection(a: Selection | null, b: Selection | null): boolean {
  if (!a || !b || a.kind !== b.kind) return false;
  if (a.kind === "key" && b.kind === "key") return a.track === b.track && a.index === b.index;
  return (a as { id: string }).id === (b as { id: string }).id;
}

/** Where a selected entry starts, or null when it isn't there (any more). */
export function timeOf(doc: TimelineDocument, selection: Selection | null, proposals: readonly Marker[] = []): number | null {
  if (!selection) return null;
  if (selection.kind === "marker") return doc.markers.find((m) => m.id === selection.id)?.time ?? null;
  if (selection.kind === "proposal") return proposals.find((m) => m.id === selection.id)?.time ?? null;
  return doc.tracks.find((t) => t.id === selection.track)?.keys[selection.index]?.time ?? null;
}
