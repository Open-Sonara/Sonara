/**
 * Sonara Migration (Phase 38): how the wizard's connection step connects each source type, read from the adapter's
 * `auth_methods` exactly as the server checks them (`services/migrate/sources.py`): export uploads, an account name,
 * a server's address and credential (or Plex's sign-in), a streaming service's sign-in, a folder on this server, or a
 * Sonara Storage location. Pure helpers; not desktop-synced; no `next/*` imports.
 */
import type { StreamingService } from "./servers";
import type { CredentialKind, ProviderInfo } from "./types";

/** The connection form a source type uses. */
export type ConnectForm = "upload" | "account" | "server" | "oauth" | "folder" | "storage" | "module";

/** A server source's ways of signing in, as the connection form offers them. */
export type SignIn = "plex_pin" | "api_key" | "token" | "password";

const CREDENTIAL_METHODS = ["api_key", "token", "password"] as const;

type Methods = Pick<ProviderInfo, "auth_methods">;

/** The form that connects a source type, or null when the server offers none this page knows. */
export function connectForm(p: Methods): ConnectForm | null {
  const m = p.auth_methods;
  if (m.includes("module")) return "module";
  if (m.includes("oauth")) return "oauth";
  if (m.includes("path")) return "folder";
  if (m.includes("storage_location")) return "storage";
  if (m.includes("username")) return "account";
  if (m.includes("plex_pin") || CREDENTIAL_METHODS.some((k) => m.includes(k))) return "server";
  if (m.includes("upload")) return "upload";
  return null;
}

/** The credential kinds the server accepts for a source type (empty: it takes none), as `credential_kinds` does. */
export function credentialKinds(p: Methods): CredentialKind[] {
  const m = p.auth_methods;
  if (m.includes("module")) return [...CREDENTIAL_METHODS];
  const kinds: CredentialKind[] = CREDENTIAL_METHODS.filter((k) => m.includes(k));
  if (m.includes("plex_pin") && !kinds.includes("token")) kinds.push("token");
  return kinds;
}

/** A server's ways of signing in, Plex's own sign-in first. */
export function signIns(p: Methods): SignIn[] {
  const out: SignIn[] = p.auth_methods.includes("plex_pin") ? ["plex_pin"] : [];
  for (const k of CREDENTIAL_METHODS) if (p.auth_methods.includes(k)) out.push(k);
  return out;
}

export const SIGN_IN_LABELS: Record<SignIn, string> = { plex_pin: "Sign in with Plex", api_key: "API key", token: "Access token", password: "User name and password" };

/** The streaming service whose sign-in a source type uses. */
export const OAUTH_SERVICES: Partial<Record<string, StreamingService>> = { spotify_api: "spotify", tidal_api: "tidal" };

/** Settings a server source may be given in the connection form, per source type (each is optional). */
export const ACCOUNT_SETTING: Partial<Record<string, { key: string; label: string; hint: string }>> = {
  plex: { key: "account_id", label: "Your Plex account ID", hint: "The server owner’s play history holds every account’s plays. Enter the account ID this sign-in belongs to (as the play history shows it) to import your own history, or leave it empty and map the accounts later." },
  jellyfin: { key: "user_id", label: "User ID", hint: "The account whose favorites, history and playlists are read when the accounts aren’t mapped. Leave it empty to map the accounts in a later step." },
  emby: { key: "user_id", label: "User ID", hint: "The account whose favorites, history and playlists are read when the accounts aren’t mapped. Leave it empty to map the accounts in a later step." },
};

/** Where a streaming sign-in returns to: the wizard on this source type (and the draft, for a template's). */
export function wizardReturn(adapter: string, planId?: string): string {
  const query = new URLSearchParams(planId ? { plan: planId, source: adapter } : { source: adapter });
  return `/migration/new?${query.toString()}`;
}

/** Sends the browser to a service's sign-in page (https only). An object so tests can replace it. */
export const signInPage = {
  open(url: string): void {
    if (/^https:\/\//i.test(url)) window.location.assign(url);
  },
};

/** A config field of a module's source type (`config_schema`), as the connection form reads it. */
export interface ModuleField {
  key: string;
  label: string;
  description: string | null;
  secret: boolean;
  required: boolean;
}

/** A module source type's fields: plain ones go to `settings.config`, secret ones to the credential's `extra`. */
export function moduleFields(p: Pick<ProviderInfo, "config_schema">): ModuleField[] {
  return Object.entries(p.config_schema ?? {}).flatMap(([key, raw]) => {
    if (!raw || typeof raw !== "object") return [];
    const field = raw as Record<string, unknown>;
    const label = typeof field.title === "string" ? field.title : typeof field.label === "string" ? field.label : key;
    return [{ key, label, description: typeof field.description === "string" ? field.description : null, secret: field.secret === true, required: field.required === true }];
  });
}
