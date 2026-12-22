/**
 * Sonara Visualizer (Phase 44): which timeline plays with a song, for the page that shows the player's picture (U1's
 * session; the timeline editor's preview uses it too).
 *
 *   const playback = new TimelinePlayback();
 *   await playback.prepare(queueIdsFromTheCurrentOne);       // asks once for up to 50 songs, loads what plays
 *   const pick = playback.forTrack(trackId);                  // { document, … } or null
 *   stage.setTimeline(pick?.document ?? null);                // the engine evaluates it by position (readPosition())
 *   // stage option onChoice(target, value): "preset" → show that preset with the cause "timeline" (see `choosePreset`)
 *
 * - Only the person's own timeline that is on and whose timing fits plays by itself (`plays` of `GET /timelines/for-track`).
 *   Shared ones are offered (`offered`) and play only when the person picks one for this time (`choose`).
 * - Documents are kept by id and version; `invalidate()` after `visualizer.settings.updated {what: "timelines"}`.
 * - Never blocks or throws into the player: a failed request leaves what was known.
 *
 * Which preset shows (`choosePreset`): the person's own choice > the timeline at this position > a rule > the rotation >
 * the default. "Why this preset?" says it with `whyPreset`.
 * Not desktop-synced; no `next/*` imports; nothing of the engine but types.
 */
import type { UUID } from "@/lib/api/types";
import type { TimelineDocument } from "@/lib/visualizer/scene/types";
import type { PresetRef } from "../types";
import { timelinesApi, type TimelineRef, type TrackTimelines, type VizTimelineDetail } from "./api";
import { choiceAt, formatTime } from "./edit";

export interface TimelinePick {
  id: UUID;
  name: string;
  version: number;
  mine: boolean;
  sharedBy: string | null;
  document: TimelineDocument;
  /** It plays because the person picked it for this time, not by itself. */
  chosen: boolean;
}

type Api = Pick<typeof timelinesApi, "forTracks" | "get">;

interface Known {
  answer: TrackTimelines;
  at: number;
}

/** How long an answer for a song counts before it is asked again (events make it stale sooner). */
const FRESH_MS = 5 * 60_000;

export class TimelinePlayback {
  private readonly api: Api;
  private readonly now: () => number;
  private readonly songs = new Map<UUID, Known>();
  private readonly documents = new Map<UUID, VizTimelineDetail>();
  /** A timeline the person picked for a song, for this session. Null: none for this song this time. */
  private readonly picked = new Map<UUID, UUID | null>();
  private readonly loading = new Map<UUID, Promise<VizTimelineDetail | null>>();
  private readonly listeners = new Set<() => void>();
  private disposed = false;

  constructor(options: { api?: Api; now?: () => number } = {}) {
    this.api = options.api ?? timelinesApi;
    this.now = options.now ?? (() => Date.now());
  }

  /** Something it knows changed (an answer or a document arrived): ask `forTrack` again. */
  onChange(listener: () => void): () => void {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  }

  private changed() {
    if (this.disposed) return;
    for (const listener of this.listeners) {
      try {
        listener();
      } catch {
        // a listener's failure isn't the timeline's
      }
    }
  }

  /**
   * The songs of the queue from the current one on: what they have is asked for once (at most 50 at a time), and the
   * document of what plays with the first ones is loaded before they start.
   */
  async prepare(trackIds: readonly UUID[], { load = 3 }: { load?: number } = {}): Promise<void> {
    const now = this.now();
    const ids = [...new Set(trackIds)].slice(0, 50);
    const ask = ids.filter((id) => {
      const known = this.songs.get(id);
      return !known || now - known.at > FRESH_MS;
    });
    if (ask.length) {
      try {
        const { items } = await this.api.forTracks(ask);
        const at = this.now();
        // Songs left out of the answer have nothing for this person.
        for (const id of ask) this.songs.set(id, { answer: { track_id: id, plays: null, timelines: [] }, at });
        for (const item of items) this.songs.set(item.track_id, { answer: item, at });
        this.changed();
      } catch {
        // offline or refused: what was known stays, nothing plays that wasn't known
      }
    }
    await Promise.all(ids.slice(0, load).map((id) => this.documentFor(id)));
  }

  /** The id of what plays with a song: picked for this time, else the person's own that plays by itself. */
  private playing(trackId: UUID): UUID | null {
    if (this.picked.has(trackId)) return this.picked.get(trackId) ?? null;
    return this.songs.get(trackId)?.answer.plays ?? null;
  }

  private async documentFor(trackId: UUID): Promise<VizTimelineDetail | null> {
    const id = this.playing(trackId);
    if (!id) return null;
    const ref = this.songs.get(trackId)?.answer.timelines.find((t) => t.id === id);
    const have = this.documents.get(id);
    if (have && (!ref || have.version >= ref.version)) return have;
    const running = this.loading.get(id);
    if (running) return running;
    const load = this.api
      .get(id)
      .then((detail) => {
        this.documents.set(id, detail);
        this.changed();
        return detail;
      })
      .catch(() => null)
      .finally(() => this.loading.delete(id));
    this.loading.set(id, load);
    return load;
  }

  /** What plays with this song now, or null (nothing, or not loaded yet: `prepare` first). */
  forTrack(trackId: UUID | null | undefined): TimelinePick | null {
    if (!trackId) return null;
    const id = this.playing(trackId);
    const detail = id ? this.documents.get(id) : undefined;
    if (!id || !detail) {
      if (id) void this.documentFor(trackId);
      return null;
    }
    return { id, name: detail.name, version: detail.version, mine: detail.mine, sharedBy: detail.shared_by, document: detail.document, chosen: this.picked.has(trackId) };
  }

  /** Timelines of this song the person could pick for this time: shared ones, and own ones that don't play by themselves. */
  offered(trackId: UUID | null | undefined): TimelineRef[] {
    if (!trackId) return [];
    const known = this.songs.get(trackId)?.answer;
    if (!known) return [];
    return known.timelines.filter((t) => t.id !== this.playing(trackId));
  }

  /** Play this timeline with the song this time (null: none this time). Resolves with what plays then. */
  async choose(trackId: UUID, timelineId: UUID | null): Promise<TimelinePick | null> {
    this.picked.set(trackId, timelineId);
    this.changed();
    if (timelineId) await this.documentFor(trackId);
    return this.forTrack(trackId);
  }

  /** Back to what plays by itself. */
  unchoose(trackId: UUID): void {
    if (this.picked.delete(trackId)) this.changed();
  }

  /** A timeline changed or went (realtime event), or everything may have: ask again next time. */
  invalidate(timelineId?: UUID | null): void {
    if (timelineId) this.documents.delete(timelineId);
    else this.documents.clear();
    this.songs.clear();
    this.changed();
  }

  dispose(): void {
    this.disposed = true;
    this.listeners.clear();
    this.songs.clear();
    this.documents.clear();
    this.picked.clear();
  }
}

// --- which preset shows ---------------------------------------------------------------------------------------------------

/** What the preset track of a timeline says at a position; null before its first key or without one. */
export function timelinePresetAt(doc: Pick<TimelineDocument, "tracks"> | null | undefined, position: number): PresetRef | null {
  const track = doc?.tracks.find((t) => t.target === "preset" && t.enabled);
  return track ? choiceAt(track, position) : null;
}

export type PresetCause = "person" | "timeline" | "rule" | "rotation" | "default";

export interface PresetCandidates {
  /** Chosen by the person (and still held by "keep my choice"). */
  person?: PresetRef | null;
  /** The timeline's preset at this position. */
  timeline?: { ref: PresetRef | null; name: string; position: number } | null;
  rule?: { ref: PresetRef; name?: string | null } | null;
  rotation?: PresetRef | null;
  fallback: PresetRef;
}

/** The person's choice beats the timeline, the timeline beats rules, rules beat the rotation, and the default comes last. */
export function choosePreset(c: PresetCandidates): { ref: PresetRef; cause: PresetCause } {
  if (c.person) return { ref: c.person, cause: "person" };
  if (c.timeline?.ref) return { ref: c.timeline.ref, cause: "timeline" };
  if (c.rule?.ref) return { ref: c.rule.ref, cause: "rule" };
  if (c.rotation) return { ref: c.rotation, cause: "rotation" };
  return { ref: c.fallback, cause: "default" };
}

/** "Why this preset?" for a preset a timeline chose. */
export function whyTimeline(pick: Pick<TimelinePick, "name" | "mine" | "sharedBy" | "chosen">, at: number | null): string {
  const whose = pick.mine ? `Your timeline “${pick.name}”` : `The timeline “${pick.name}”${pick.sharedBy ? ` that ${pick.sharedBy} shares` : ""}`;
  const when = at === null ? "" : ` at ${formatTime(at, 1)}`;
  return `${whose} chose it for this song${when}. A preset you choose yourself comes first.`;
}

/** The time of the preset key that applies at a position (for `whyTimeline`). */
export function presetKeyTime(doc: Pick<TimelineDocument, "tracks"> | null | undefined, position: number): number | null {
  const track = doc?.tracks.find((t) => t.target === "preset" && t.enabled);
  let at: number | null = null;
  for (const k of track?.keys ?? []) {
    if (k.time > position) break;
    at = k.time;
  }
  return at;
}
