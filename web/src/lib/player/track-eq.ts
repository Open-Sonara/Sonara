import { create } from "zustand";
import { eqApi } from "@/lib/api/endpoints";
import type { EqChain, TrackEq, TrackEqMode } from "@/lib/api/types";

/**
 * Songs' own EQs (Phase 32), fetched ahead for the songs the decks play next and cached. Asks are gathered into one
 * request (`GET /me/track-eq/lookup`, up to 50 songs), each song is asked again only after a while, and a failed ask
 * backs off: meanwhile the song plays with the default EQ. Shared with Sonara Desktop: no `next/*` imports.
 */

/** A known song's EQ, or null when it uses the default. Songs not asked about yet are absent. */
interface TrackEqState {
  byTrack: Record<string, TrackEq | null>;
  /** Songs whose last ask failed (and that aren't known): the editor says so instead of waiting. */
  failed: Record<string, true>;
  setMany: (entries: [string, TrackEq | null][]) => void;
  setFailed: (ids: string[]) => void;
  reset: () => void;
}

export const useTrackEqStore = create<TrackEqState>()((set) => ({
  byTrack: {},
  failed: {},
  setMany: (entries) =>
    set((s) => {
      const failed = { ...s.failed };
      for (const [id] of entries) delete failed[id];
      return { byTrack: { ...s.byTrack, ...Object.fromEntries(entries) }, failed };
    }),
  setFailed: (ids) => set((s) => ({ failed: { ...s.failed, ...Object.fromEntries(ids.map((id) => [id, true as const])) } })),
  reset: () => set({ byTrack: {}, failed: {} }),
}));

/** How long an answer is trusted before the song is asked about again (another device may have changed it). */
export const TRACK_EQ_TTL_MS = 10 * 60_000;
/** After a failed ask, wait this long before asking about the same songs again. */
export const TRACK_EQ_RETRY_MS = 60_000;
const BATCH = 50;

const askedAt = new Map<string, number>();
const inFlight = new Set<string>();
let queued = new Set<string>();
let timer: ReturnType<typeof setTimeout> | null = null;
let enabled = false;
let generation = 0;
/** Songs asked about before anyone was signed in (the queue is restored before the session is known). */
let waiting = new Set<string>();

/** Turned on while someone is signed in (asks need a session); songs asked about meanwhile are asked about then. */
export function setTrackEqEnabled(on: boolean): void {
  enabled = on;
  if (on && waiting.size > 0) {
    const ids = [...waiting];
    waiting = new Set();
    requestTrackEqs(ids);
  }
}

/** Forgets everything (another person signed in). */
export function resetTrackEqs(): void {
  generation += 1;
  askedAt.clear();
  inFlight.clear();
  queued = new Set();
  if (timer !== null) clearTimeout(timer);
  timer = null;
  for (const pending of saveTimers.values()) clearTimeout(pending);
  saveTimers.clear();
  useTrackEqStore.getState().reset();
}

/** The song's EQ if known (null: the default; undefined: not known yet, so the default too). */
export function trackEqFor(trackId: string | null | undefined): TrackEq | null | undefined {
  return trackId ? useTrackEqStore.getState().byTrack[trackId] : undefined;
}

/** Asks about these songs unless they were asked about recently; asks made in the same moment share a request. */
export function requestTrackEqs(ids: readonly (string | null | undefined)[], options: { force?: boolean } = {}): void {
  if (!enabled) {
    for (const id of ids) if (id) waiting.add(id);
    return;
  }
  const now = Date.now();
  for (const id of ids) {
    if (!id || inFlight.has(id)) continue;
    const at = askedAt.get(id);
    if (!options.force && at !== undefined && now - at < TRACK_EQ_TTL_MS) continue;
    queued.add(id);
  }
  if (queued.size > 0 && timer === null) timer = setTimeout(() => void flush(), 0);
}

async function flush(): Promise<void> {
  timer = null;
  const ids = [...queued].slice(0, BATCH);
  queued = new Set([...queued].slice(BATCH));
  if (ids.length === 0) return;
  if (queued.size > 0) timer = setTimeout(() => void flush(), 0);
  const started = generation;
  for (const id of ids) inFlight.add(id);
  try {
    const answer = await eqApi.lookupTrackEqs(ids);
    if (started !== generation) return;
    const found = new Map(answer.items.map((eq) => [eq.track_id, eq]));
    const now = Date.now();
    for (const id of ids) askedAt.set(id, now);
    // A song being edited keeps what the editor plays until its save is done.
    useTrackEqStore.getState().setMany(ids.filter((id) => !saveTimers.has(id)).map((id) => [id, found.get(id) ?? null]));
  } catch {
    // The API can't be reached (offline, signed out): these songs play with the default EQ; ask again later.
    if (started !== generation) return;
    const retryAt = Date.now() - TRACK_EQ_TTL_MS + TRACK_EQ_RETRY_MS;
    for (const id of ids) askedAt.set(id, retryAt);
    useTrackEqStore.getState().setFailed(ids);
  } finally {
    if (started === generation) for (const id of ids) inFlight.delete(id);
    if (queued.size > 0 && timer === null) timer = setTimeout(() => void flush(), 0);
  }
}

/** Saves a song's own EQ and plays it at once. */
export async function saveTrackEq(trackId: string, body: EqChain & { mode: TrackEqMode }): Promise<TrackEq> {
  const saved = await eqApi.putTrackEq(trackId, body);
  askedAt.set(trackId, Date.now());
  useTrackEqStore.getState().setMany([[trackId, saved]]);
  return saved;
}

const saveTimers = new Map<string, ReturnType<typeof setTimeout>>();
export const TRACK_EQ_SAVE_DELAY_MS = 600;

function cancelSave(trackId: string): void {
  const timer = saveTimers.get(trackId);
  if (timer !== undefined) clearTimeout(timer);
  saveTimers.delete(trackId);
}

/** Back to the default EQ for this song. */
export async function removeTrackEq(trackId: string): Promise<void> {
  cancelSave(trackId);
  await eqApi.removeTrackEq(trackId);
  askedAt.set(trackId, Date.now());
  useTrackEqStore.getState().setMany([[trackId, null]]);
}

/**
 * An edit in the editor: heard at once, saved shortly after the last change (closing the editor doesn't cancel
 * the save). When the save fails, `onError` is told and the stored EQ is fetched again.
 */
export function editTrackEq(trackId: string, body: EqChain & { mode: TrackEqMode }, onError?: (error: unknown) => void): void {
  const current = useTrackEqStore.getState().byTrack[trackId];
  useTrackEqStore.getState().setMany([[trackId, { track_id: trackId, updated_at: current?.updated_at ?? new Date().toISOString(), ...body }]]);
  cancelSave(trackId);
  saveTimers.set(
    trackId,
    setTimeout(() => {
      saveTimers.delete(trackId);
      saveTrackEq(trackId, body).catch((error: unknown) => {
        onError?.(error);
        requestTrackEqs([trackId], { force: true });
      });
    }, TRACK_EQ_SAVE_DELAY_MS),
  );
}

/** Whether an edit of this song's EQ is waiting to be saved. */
export function trackEqSavePending(trackId: string): boolean {
  return saveTimers.has(trackId);
}
