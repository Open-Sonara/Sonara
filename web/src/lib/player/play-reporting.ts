import { playbackApi } from "@/lib/api/endpoints";
import { safeStorage } from "@/lib/utils/safe-storage";
import { REPORT_SCHEMA, type CutOffPlay, type ListeningReporter, type PlayMemory } from "./listening-reporter";
import { PlayOutbox } from "./play-outbox";

/**
 * What the app around the player tells it about reporting plays (Phase 43), and the other way round: which account and
 * server it reports to, and the play in progress for Sonara Connect. The web app sets it in components/player/audio-engine
 * (PlaybackSettingsSync); Sonara Desktop does the same with its own client name.
 */

interface ReportingSession {
  /** Names the account (and the server, where an app knows several); null when signed out. */
  account: string | null;
  /** `features.playback_events` of the server; 1 for servers that don't say. */
  version: number;
  /** "web", "desktop", or a short name of another client. */
  client: string;
  /** The app knows its server can't be reached, whatever the browser says about the network (Sonara Desktop away from
   *  home plays its downloads). */
  away: boolean;
}

const session: ReportingSession = { account: null, version: 1, client: "web", away: false };
const listeners = new Set<() => void>();

/** What the server understands: 2 = the optional fields, batches, diagnostics and queue sources. */
export const reportVersion = (): number => session.version;
export const reportClient = (): string => session.client;
export const richReports = (): boolean => session.version >= REPORT_SCHEMA && session.account !== null;
/** What plays now plays without the server: from a copy on this device. */
export const playingOffline = (): boolean => session.away || (typeof navigator !== "undefined" && navigator.onLine === false);

export const playOutbox = new PlayOutbox({
  transport: { event: (body, options) => playbackApi.event(body, options), batch: (body) => playbackApi.events(body) },
  version: reportVersion,
});

export function setReportingSession(next: Partial<ReportingSession>): void {
  const before = session.account;
  Object.assign(session, next);
  if (session.account !== before) {
    playOutbox.setAccount(session.account);
    for (const listener of listeners) listener();
  }
}

/** Called when someone else signs in (or out). */
export function onReportingAccount(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

let reporter: ListeningReporter | null = null;
let cutOff: (() => void) | null = null;

/** Before signing out: the play under way ends, and gets a moment to reach the server; what can't is forgotten. */
export async function leaveReporting(): Promise<void> {
  cutOff?.();
  await playOutbox.leave();
  cutOffPlays.save(null);
  setReportingSession({ account: null });
}

/** The listening history was deleted (`since`: only from then on): plays this device still holds go too. */
export async function forgetWaitingPlays(since?: Date): Promise<void> {
  cutOffPlays.save(null);
  await playOutbox.clear(since);
}

/** Sends waiting plays when the connection is back or the page is shown again. Returns the cleanup. */
export function watchConnection(): () => void {
  const flush = () => void playOutbox.flush();
  const shown = () => {
    if (document.visibilityState === "visible") flush();
  };
  window.addEventListener("online", flush);
  document.addEventListener("visibilitychange", shown);
  return () => {
    window.removeEventListener("online", flush);
    document.removeEventListener("visibilitychange", shown);
  };
}

// --- the play that was cut off ------------------------------------------------------------------------------------

const CUT_OFF_KEY = "sonara.player.cut-off";

/** Survives a reload, so the song that goes on afterwards is the same play. Holds ids only, for the account it's of. */
export const cutOffPlays: PlayMemory = {
  load() {
    try {
      const { account, ...play } = JSON.parse(safeStorage.getItem(CUT_OFF_KEY) ?? "null") as CutOffPlay & { account: string };
      const valid = account === session.account && typeof play.id === "string" && typeof play.trackId === "string" && Number.isFinite(play.position) && Number.isFinite(play.at);
      return valid ? play : null;
    } catch {
      return null;
    }
  },
  save(play) {
    if (play && session.account) safeStorage.setItem(CUT_OFF_KEY, JSON.stringify({ ...play, account: session.account }));
    else safeStorage.removeItem(CUT_OFF_KEY);
  },
};

// --- for Sonara Connect -------------------------------------------------------------------------------------------

/** The engine's reporter, and how to end its play when another device takes over. */
export function setActiveReporter(next: ListeningReporter | null, stop: (() => void) | null = null): void {
  reporter = next;
  cutOff = stop;
}

/** The play of `trackId` in progress here, for the device that takes over. */
export const currentPlayId = (trackId: string): string | null => (reporter?.activeTrackId === trackId ? reporter.activeId : null);

/** Another device plays now: the play here is over, and goes on there. */
export const handOverPlay = (): void => cutOff?.();

/** Playback comes here from another device: its play goes on. */
export function expectPlay(play: { id?: string | null; trackId?: string | null; position: number }): void {
  if (play.id && play.trackId) reporter?.expect({ id: play.id, trackId: play.trackId, position: play.position });
}
