import type { LinkPreview, MusicProvider } from "@/lib/api/types";
import { isApiError } from "@/lib/api/errors";

export const CAPABILITY_LABELS: Record<string, string> = {
  track_search: "Track search",
  album_search: "Album search",
  artist_search: "Artist search",
  playlist_import: "Playlist import",
  playlist_export: "Playlist export",
  playlist_sync: "Playlist sync",
  catalog_metadata: "Catalog metadata",
  artwork: "Artwork",
  music_videos: "Music videos",
  audio_previews: "Previews",
  recommendations: "Recommendations",
  authorized_streaming: "Streaming (your library)",
  authorized_acquisition: "Authorized acquisition",
  library_import: "Library import",
  history_import: "History import",
  oauth: "Account sign-in",
  tracklists: "Tracklists (compilations)",
};

export function capabilityLabel(c: string): string {
  return CAPABILITY_LABELS[c] ?? c.replace(/_/g, " ");
}

export const MATCH_LABELS: Record<string, string> = { matched: "In your library", review: "Needs review", unmatched: "Not in your library" };

/** Services whose catalogs can be searched from the imports page, when they're set up and can search tracks. */
const SEARCHABLE = ["deezer", "apple_music", "musicbrainz", "tidal", "soundcloud", "jamendo"];

export function searchableProviders(providers: MusicProvider[]): MusicProvider[] {
  return providers.filter((p) => SEARCHABLE.includes(p.id) && p.available && p.enabled && p.capabilities.includes("track_search"));
}

/** A link preview, summarized: "12 in your library · 3 to review · 1 not found". */
export function previewSummary(p: Pick<LinkPreview, "counts" | "total" | "shown">): string {
  const parts = [
    p.counts.matched ? `${p.counts.matched.toLocaleString("en-US")} in your library` : null,
    p.counts.review ? `${p.counts.review.toLocaleString("en-US")} to review` : null,
    p.counts.unmatched ? `${p.counts.unmatched.toLocaleString("en-US")} not found` : null,
  ].filter(Boolean);
  const head = parts.length > 0 ? parts.join(" · ") : "No tracks";
  return p.shown < p.total ? `${head} (first ${p.shown.toLocaleString("en-US")} of ${p.total.toLocaleString("en-US")} shown)` : head;
}

/** Services whose settings (the app, your account, your playlists) open from their row in Settings → Integrations. */
export const SERVICE_SETTINGS = { spotify: "Spotify", tidal: "TIDAL" } as const;
export type ServiceWithSettings = keyof typeof SERVICE_SETTINGS;

export function hasServiceSettings(id: string): id is ServiceWithSettings {
  return Object.hasOwn(SERVICE_SETTINGS, id);
}

/** The integrations page, with the service's settings open when it has any. */
export function serviceSettingsHref(id: string | null | undefined): string {
  return id && hasServiceSettings(id) ? `/settings/integrations?settings=${id}` : "/settings/integrations";
}

/** `?settings=spotify` → "spotify" (anything else → null). */
export function serviceSettingsParam(value: string | null): ServiceWithSettings | null {
  return value && hasServiceSettings(value) ? value : null;
}

export type LinkError = { message: string; settingsLink: boolean; settingsHref: string };

/** What went wrong with a pasted link, by `error.code` (`integration_<reason>`). */
export function linkError(error: unknown): LinkError {
  const code = isApiError(error) ? error.code : "";
  const providerId = isApiError(error) && error.details && typeof error.details.provider === "string" ? error.details.provider : null;
  const provider = providerId ? providerName(providerId) : "That service";
  const settingsHref = serviceSettingsHref(providerId);
  switch (code) {
    case "integration_unrecognized":
      return {
        message: "That doesn’t look like a link Sonara knows, and it isn’t a feed. Paste a link to a playlist, album, artist or track on a supported service, or an RSS or podcast feed address.",
        settingsLink: false,
        settingsHref,
      };
    case "integration_unsupported":
      return { message: `${provider} links of this kind can’t be imported.`, settingsLink: false, settingsHref };
    case "integration_auth_required":
      return { message: `${provider} needs your connected account first.`, settingsLink: true, settingsHref };
    case "integration_disabled":
      return { message: `${provider} is turned off on this server. An administrator can turn it on in Settings → Integrations.`, settingsLink: false, settingsHref };
    case "integration_unavailable":
      return { message: `${provider} isn’t reachable right now. Try again later.`, settingsLink: false, settingsHref };
    case "integration_not_found":
      return { message: "Nothing was found at that link. It may be private or deleted.", settingsLink: false, settingsHref };
    case "integration_provider_error":
      return { message: `${provider} answered with an error. Try again later.`, settingsLink: false, settingsHref };
    default:
      return { message: isApiError(error) && error.message ? error.message : "Couldn’t read that link.", settingsLink: false, settingsHref };
  }
}

const NAMES: Record<string, string> = {
  spotify: "Spotify",
  youtube: "YouTube",
  deezer: "Deezer",
  apple_music: "Apple Music",
  musicbrainz: "MusicBrainz",
  listenbrainz: "ListenBrainz",
  jamendo: "Jamendo",
  internet_archive: "Internet Archive",
  tidal: "TIDAL",
  soundcloud: "SoundCloud",
  feeds: "Feeds",
  feed: "Feed",
  local: "Your library",
};

/**
 * Services that can't be used yet but could be, once configured (Jamendo without a client ID), versus those this
 * build doesn't offer at all (TIDAL, Qobuz…): the first kind declares capabilities.
 */
export function isConfigurable(provider: Pick<MusicProvider, "available" | "capabilities">): boolean {
  return !provider.available && provider.capabilities.length > 0;
}

/**
 * Why a provider can't be used: the server's reason, else what it needs ("Needs a free client ID from
 * developer.jamendo.com, added in Settings → Integrations → API keys").
 */
export function unavailableReason(provider: Pick<MusicProvider, "reason" | "requires">): string {
  if (provider.reason) return provider.reason;
  if (provider.requires) return `Needs ${provider.requires}`;
  return "Not available in this build.";
}

/** What a service that only needs setting up is missing, without repeating the "Not set up" badge next to it. */
export function setupReason(provider: Pick<MusicProvider, "reason" | "requires">): string {
  const text = unavailableReason(provider).replace(/^not set up:\s*/i, "");
  return text.charAt(0).toUpperCase() + text.slice(1);
}

/**
 * A service that works, but with less than it could (SoundCloud without app credentials describes single track links
 * through oEmbed). Its `requires` says what more needs ("For search, playlists and downloads: …").
 */
export function limitedNote(provider: Pick<MusicProvider, "id" | "available" | "capabilities" | "requires">): string | null {
  if (!provider.available || !provider.requires || !/^for /i.test(provider.requires)) return null;
  if (provider.id === "soundcloud") {
    // Its `requires` stays the same once the credentials are added; then it can search, and nothing is missing.
    if (provider.capabilities.includes("track_search")) return null;
    return "Without app credentials, only single track links work: they’re described through SoundCloud’s oEmbed.";
  }
  return "Works with what it has now; more needs setting up.";
}

/** "Needs: …", unless the server's text already says what it is for ("For search, …: …"). */
export function requiresText(requires: string): string {
  return /^for /i.test(requires) ? requires : `Needs: ${requires}`;
}

export function providerName(id: string): string {
  return NAMES[id] ?? id.replace(/_/g, " ").replace(/^./, (c) => c.toUpperCase());
}

export const HISTORY_STATES: Record<string, string> = { queued: "Queued", running: "Importing…", paused: "Paused", completed: "Finished", failed: "Failed" };
