/**
 * Scrobbling (Phase 43): a person's accounts at ListenBrainz (or a server that speaks its protocol) and Last.fm that get
 * their plays (`/api/v1/scrobbling`), and the server's `scrobbling` settings group for administrators. Independent of
 * Sonara Insights.
 * Not desktop-synced; no `next/*` imports.
 */
import { api } from "@/lib/api/client";
import { errorMessage, isApiError } from "@/lib/api/errors";
import type { ISODateTime, UUID } from "@/lib/api/types";
import { formatRelativeTime } from "@/lib/utils/format";

export type ScrobbleServiceId = "listenbrainz" | "custom" | "lastfm";
export type ScrobbleState = "ok" | "retrying" | "paused" | "disconnected" | "off";

export interface ScrobbleService {
  id: ScrobbleServiceId;
  name: string;
  available: boolean;
  /** Why it isn't available: an administrator turned it off, or Last.fm's key and secret are missing. */
  reason: "off" | "no_server_key" | null;
}

/** The switches of one account, each saved at once. */
export interface ScrobbleSwitches {
  paused: boolean;
  now_playing: boolean;
  include_private: boolean;
  include_subsonic: boolean;
  include_explicit: boolean;
  sync_loved: boolean;
}

export interface ScrobbleAccount extends ScrobbleSwitches {
  id: UUID;
  service: "listenbrainz" | "lastfm";
  /** The address of a compatible server; null for the service itself. */
  server: string | null;
  name: string;
  external_user: string;
  state: ScrobbleState;
  /** What is wrong and what to do, as a sentence. */
  problem: string | null;
  problem_code: string | null;
  retry_at: ISODateTime | null;
  connected_at: ISODateTime;
  last_sent_at: ISODateTime | null;
  sent: number;
  waiting: number;
  not_sent: number;
}

export interface Scrobbling {
  enabled: boolean;
  services: ScrobbleService[];
  max_accounts: number;
  history_enabled: boolean;
  share_while_history_off: boolean;
  accounts: ScrobbleAccount[];
}

export interface NotSentItem {
  id: UUID;
  kind: "play" | "love";
  track_id: UUID | null;
  title: string | null;
  artist: string | null;
  started_at: ISODateTime;
  reason: string;
  reason_code: string | null;
  can_retry: boolean;
}

/** The `scrobbling` settings group (`system.manage`). */
export interface ScrobblingServerSettings {
  enabled: boolean;
  lastfm: boolean;
  listenbrainz: boolean;
  custom_servers: boolean;
  allow_private_networks: boolean;
}

const BASE = "/scrobbling";
const account = (id: UUID) => `${BASE}/accounts/${encodeURIComponent(id)}`;

export const scrobblingApi = {
  get: () => api.get<Scrobbling>(BASE),
  shareWhileHistoryOff: (share: boolean) => api.patch<Scrobbling>(BASE, { share_while_history_off: share }),
  connectListenBrainz: (body: { token: string; address?: string }) => api.post<ScrobbleAccount>(`${BASE}/listenbrainz`, body),
  authorizeLastfm: () => api.post<{ authorize_url: string }>(`${BASE}/lastfm/authorize`),
  change: (id: UUID, changes: Partial<ScrobbleSwitches>) => api.patch<ScrobbleAccount>(account(id), changes),
  check: (id: UUID) => api.post<ScrobbleAccount>(`${account(id)}/check`),
  notSent: (id: UUID) => api.get<NotSentItem[]>(`${account(id)}/not-sent`),
  retry: (id: UUID, ids?: UUID[]) => api.post<{ retried: number; left: number }>(`${account(id)}/retry`, ids ? { ids } : {}),
  disconnect: (id: UUID) => api.delete<void>(account(id)),
  settings: () => api.get<ScrobblingServerSettings>("/settings/scrobbling"),
  saveSettings: (value: ScrobblingServerSettings) => api.put<ScrobblingServerSettings>("/settings/scrobbling", value),
};

export const scrobblingKeys = {
  all: ["scrobbling"] as const,
  overview: ["scrobbling", "overview"] as const,
  notSent: (id: UUID) => ["scrobbling", "not-sent", id] as const,
  settings: ["settings", "scrobbling"] as const,
};

export const SCROBBLING_PATH = "/settings/integrations/scrobbling";
export const LISTENBRAINZ_TOKEN_URL = "https://listenbrainz.org/settings/";

export type LastfmCallbackResult = { kind: "connected" } | { kind: "error"; message: string } | null;

/** Reads `?lastfm=connected` / `?lastfm=error&message=…`, which the server adds when Last.fm sent the browser back. */
export function lastfmCallbackResult(params: Pick<URLSearchParams, "get">): LastfmCallbackResult {
  const value = params.get("lastfm");
  if (value === "connected") return { kind: "connected" };
  if (value === "error") return { kind: "error", message: params.get("message")?.trim() || "Last.fm didn’t complete the sign-in. Start again." };
  return null;
}

const STATES: Record<ScrobbleState, { label: string; tone: "good" | "warning" | "bad" | "neutral" }> = {
  ok: { label: "Connected", tone: "good" },
  retrying: { label: "Waiting to try again", tone: "warning" },
  paused: { label: "Paused", tone: "neutral" },
  disconnected: { label: "Connect again", tone: "bad" },
  off: { label: "Turned off by an administrator", tone: "neutral" },
};

export function stateOf(account: Pick<ScrobbleAccount, "state">) {
  return STATES[account.state];
}

/** "Ana on Last.fm": what buttons about one of several accounts are called. */
export function accountLabel(account: Pick<ScrobbleAccount, "external_user" | "name">): string {
  return `${account.external_user} on ${account.name}`;
}

const plays = (n: number) => `${n.toLocaleString()} ${n === 1 ? "play" : "plays"}`;

/** "128 plays sent, the last one 5 minutes ago", "nothing sent yet"; with what waits. */
export function activityText(account: Pick<ScrobbleAccount, "sent" | "last_sent_at" | "waiting">, now?: Date): string {
  const sent = account.sent ? `${plays(account.sent)} sent${account.last_sent_at ? `, the last one ${formatRelativeTime(account.last_sent_at, now)}` : ""}` : "Nothing sent yet";
  return account.waiting ? `${sent} · ${account.waiting.toLocaleString()} waiting` : sent;
}

/** Why a service can't be connected, for the person reading it; null when it can. */
export function unavailableText(service: ScrobbleService, isAdmin: boolean): string | null {
  if (service.available) return null;
  if (service.reason === "no_server_key")
    return isAdmin
      ? "Needs your Last.fm API key and shared secret. Add them under Settings → Integrations → API keys."
      : "Needs an API key that an administrator of this server has to add.";
  return isAdmin ? "Turned off for this server (below)." : "An administrator turned this off.";
}

/** The server's message for the field it is about, with a capital letter; else the whole message. */
export function fieldMessage(error: unknown, field: string, fallback: string): string {
  const text = isApiError(error) ? error.fieldErrors[field] : undefined;
  if (!text) return errorMessage(error, fallback);
  const sentence = text[0].toUpperCase() + text.slice(1);
  return /[.!?]$/.test(sentence) ? sentence : `${sentence}.`;
}

/** What a retry did: `left` are too old for the service, or still miss what it needs. */
export function retriedText({ retried, left }: { retried: number; left: number }): string {
  if (!retried) return left ? "None of them can be sent: they’re too old, or still miss what the service needs." : "There was nothing to send again.";
  return left ? `Sending ${retried.toLocaleString()} again. ${left.toLocaleString()} can’t be sent anymore.` : `Sending ${retried.toLocaleString()} again`;
}

/** Keeps the page current while something waits; asks nothing otherwise. */
export function refetchWhileWaiting(data: Scrobbling | undefined): number | false {
  return data?.accounts.some((a) => a.waiting > 0 && a.state === "ok") ? 5_000 : false;
}
