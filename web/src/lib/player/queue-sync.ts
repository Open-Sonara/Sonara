import type { PatchQueueRequest, PutQueueRequest, QueueEntrySource, RepeatModeApi } from "@/lib/api/types";
import { serverContext, type PlaybackContext, type PlaySource, type QueueEntry, type RepeatMode } from "./types";

/** The parts of the local queue the server remembers. */
export interface QueueSnapshot {
  trackIds: string[];
  index: number;
  shuffle: boolean;
  repeat: RepeatMode;
  /** Phase 43: what put each track there, as far as the server keeps it. Not compared: it never changes by itself. */
  sources?: QueueEntrySource[];
}

/** A source as the server's queue keeps it: the kind, with which one it was after a colon. */
const sourceForServer = (source: PlaySource | undefined): QueueEntrySource => (!source ? "context" : source.ref ? `${source.kind}:${source.ref}` : source.kind);

/** What the server's queue says about its tracks' sources, for the player. */
export function sourcesFromServer(sources: readonly QueueEntrySource[] | undefined): (PlaySource | null)[] {
  return (sources ?? []).map((source) => {
    if (source === "context" || source === "user") return null;
    const colon = source.indexOf(":");
    // an unknown kind (a newer server) goes back as it came; the server names it "other" when a play says so
    const kind = (colon < 0 ? source : source.slice(0, colon)) as PlaySource["kind"];
    return colon < 0 ? { kind } : { kind, ref: source.slice(colon + 1) };
  });
}

export type QueueSyncPlan =
  | { kind: "none" }
  | { kind: "put" }
  | { kind: "patch"; fields: Pick<PatchQueueRequest, "current_index" | "shuffle" | "repeat_mode"> };

export const SERVER_QUEUE_LIMIT = 2000;

export function snapshotOf(state: { queue: QueueEntry[]; index: number; shuffle: boolean; repeat: RepeatMode }): QueueSnapshot {
  return {
    trackIds: state.queue.map((e) => e.track.id),
    index: state.index < 0 ? 0 : state.index,
    shuffle: state.shuffle,
    repeat: state.repeat,
    sources: state.queue.map((e) => sourceForServer(e.source)),
  };
}

function sameIds(a: string[], b: string[]): boolean {
  return a.length === b.length && a.every((id, i) => id === b[i]);
}

/**
 * Decides how to bring the server in line with the local queue: replace it
 * (PUT) when the track list changed, patch the small fields otherwise.
 * `previous` is the last state known to match the server.
 */
export function planQueueSync(previous: QueueSnapshot | null, next: QueueSnapshot): QueueSyncPlan {
  if (!previous) return next.trackIds.length > 0 ? { kind: "put" } : { kind: "none" };
  if (!sameIds(previous.trackIds, next.trackIds)) return { kind: "put" };
  const fields: Pick<PatchQueueRequest, "current_index" | "shuffle" | "repeat_mode"> = {};
  if (previous.index !== next.index) fields.current_index = next.index;
  if (previous.shuffle !== next.shuffle) fields.shuffle = next.shuffle;
  if (previous.repeat !== next.repeat) fields.repeat_mode = next.repeat as RepeatModeApi;
  return Object.keys(fields).length > 0 ? { kind: "patch", fields } : { kind: "none" };
}

/** Keeps at most `limit` track ids around the current index (the server caps the queue). */
export function windowForServer(trackIds: string[], index: number, limit = SERVER_QUEUE_LIMIT): { trackIds: string[]; index: number } {
  if (trackIds.length <= limit) return { trackIds, index: Math.max(0, Math.min(index, Math.max(0, trackIds.length - 1))) };
  const before = Math.min(index, Math.floor(limit / 4));
  const start = Math.max(0, Math.min(index - before, trackIds.length - limit));
  return { trackIds: trackIds.slice(start, start + limit), index: index - start };
}

/**
 * Whether the server's queue is this local one: the same as much of it as the server keeps (a long queue is saved as
 * a window around the current track), with the same index, shuffle and repeat.
 */
export function serverHolds(server: QueueSnapshot, local: QueueSnapshot): boolean {
  const windowed = windowForServer(local.trackIds, local.index);
  return planQueueSync(server, { ...local, trackIds: windowed.trackIds, index: windowed.index }).kind === "none";
}

export function putBodyFor(
  snapshot: QueueSnapshot,
  positionMs: number,
  options: { context?: PlaybackContext | null; expectedVersion?: number; /** The server knows `sources`. */ withSources?: boolean } = {},
): PutQueueRequest {
  const windowed = windowForServer(snapshot.trackIds, snapshot.index);
  const start = snapshot.index - windowed.index;
  const sources = options.withSources ? snapshot.sources?.slice(start, start + windowed.trackIds.length) : undefined;
  return {
    track_ids: windowed.trackIds,
    current_index: windowed.index,
    position_ms: Math.max(0, Math.round(positionMs)),
    shuffle: snapshot.shuffle,
    repeat_mode: snapshot.repeat as RepeatModeApi,
    context: serverContext(options.context),
    ...(options.expectedVersion !== undefined ? { expected_version: options.expectedVersion } : {}),
    ...(sources?.some((s) => s !== "context") ? { sources } : {}),
  };
}
