/**
 * Sonara Migration (Phase 38), MS: the client for server and streaming sources. A source's accounts (for user
 * mapping), your Spotify and TIDAL connections with whether a migration may read your library yet (incremental
 * consent: library access is asked for only when you start a migration), and Plex's PIN sign-in for a Plex source.
 * Tokens never come back from these routes. MX's source pages render them; MS has no composition part.
 * Not desktop-synced; no `next/*` imports.
 */
import { api } from "@/lib/api/client";
import type { UUID } from "@/lib/api/types";
import { migrationKeys } from "./api";
import type { MigrationCategory, SupportLevel } from "./types";

const enc = encodeURIComponent;

export const serverKeys = {
  connections: [...migrationKeys.all, "connections"] as const,
  users: (sourceId: UUID) => [...migrationKeys.source(sourceId), "users"] as const,
};

/** One of a source's accounts, never matched to a Sonara account automatically. */
export interface SourceUser {
  source_user_id: string;
  /** As the source names it (plain text). */
  name: string;
  display_name: string | null;
  is_admin: boolean;
  /** What the source's credentials can read of this account, per personal category. */
  readable: Partial<Record<MigrationCategory, SupportLevel>>;
}

export interface StreamingConnection {
  /** Whether the server has this service's client set up. */
  configured: boolean;
  connected: boolean;
  status: string | null;
  provider_account_id: UUID | null;
  display_name: string | null;
  /** Connected and allowed to read your library: a migration can read everything the service offers. */
  library_access: boolean;
  /** What a migration still needs you to allow (sign in again with `authorize`). */
  missing_scopes: string[];
}

export interface StreamingConnections {
  spotify: StreamingConnection;
  tidal: StreamingConnection;
}

export type StreamingService = keyof StreamingConnections;

export interface PlexPin {
  pin_id: string;
  /** The code plex.tv shows the person. */
  code: string;
  /** Open in a new tab; the person approves Sonara there. */
  auth_url: string;
  expires_at: string;
}

export type PlexPinState = "waiting" | "connected" | "expired";

/** How often to ask whether a Plex sign-in was approved. */
export const PLEX_PIN_POLL_MS = 2000;

export const serversApi = {
  /** A source's accounts and what each one's data its credentials can read (administrators). */
  users: (sourceId: UUID) => api.get<{ items: SourceUser[] }>(`/migration/sources/${enc(sourceId)}/users`),
  connections: () => api.get<StreamingConnections>("/migration/connections"),
  /** The sign-in address that also asks to read your library. The sign-in comes back to `returnTo` (a Migration center
   * page, with `?spotify=connected` or `?tidal=error&message=…` added), else to the Integrations page. */
  authorize: (service: StreamingService, returnTo?: string) => api.post<{ authorize_url: string }>(`/migration/connections/${service}/authorize`, returnTo ? { return_to: returnTo } : undefined),
  startPlexPin: (sourceId: UUID) => api.post<PlexPin>(`/migration/sources/${enc(sourceId)}/plex/pin`),
  checkPlexPin: (sourceId: UUID, pinId: string) => api.post<{ state: PlexPinState }>(`/migration/sources/${enc(sourceId)}/plex/pin/${enc(pinId)}`),
};

/** A connection's state as one line for the source page. */
export function connectionSummary(service: StreamingService, c: StreamingConnection): string {
  const name = service === "spotify" ? "Spotify" : "TIDAL";
  if (!c.configured) return `${name} isn't set up on this server. An administrator adds it under Settings, Integrations.`;
  if (!c.connected) return c.status ? `Your ${name} connection needs attention (${c.status}). Connect it again.` : `Connect your ${name} account to migrate from it.`;
  if (!c.library_access) {
    const what = service === "spotify" ? "saved tracks and albums, followed artists and recent plays" : "favorites";
    return `Connected as ${c.display_name || name}. To import your ${what}, allow library access (playlists already work).`;
  }
  return `Connected as ${c.display_name || name}, with library access.`;
}
