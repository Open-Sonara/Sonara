import type { AcquisitionProvider, AcquisitionProviderStatus, AuthorizedSource, SourceScope, Subscription } from "@/lib/api/types";
import { providerName } from "@/lib/services/services";

export interface ScopeOption {
  value: SourceScope;
  title: string;
  description: string;
  /** Example link for the address field (provider-wide grants have none). */
  placeholder?: string;
  /** Short name in the list of grants ("Artist", "Item", "Feed"…). */
  label: string;
}

export interface AcquisitionProviderInfo {
  id: AcquisitionProvider;
  name: string;
  /** "YouTube", "the Internet Archive", "any feed": completes "everything from …". */
  everythingFrom: string;
  /** What the link field asks for, by scope. */
  linkError: string;
  scopes: ScopeOption[];
  /** What a provider-wide grant lets people do. */
  providerWarning: string;
  /** The service's own limits, always applied. */
  note?: string;
}

/** What each service's grants mean (docs/API.md "Acquisition"). The provider-wide scope always needs confirmation. */
export const ACQUISITION_PROVIDERS: AcquisitionProviderInfo[] = [
  {
    id: "youtube",
    name: "YouTube",
    everythingFrom: "YouTube",
    linkError: "Paste the YouTube link for this video, playlist or channel.",
    scopes: [
      { value: "video", title: "One video", description: "Only this exact video.", placeholder: "https://www.youtube.com/watch?v=…", label: "Video" },
      { value: "playlist", title: "A playlist", description: "Every video in the playlist, including ones added later.", placeholder: "https://www.youtube.com/playlist?list=…", label: "Playlist" },
      { value: "channel", title: "A channel", description: "Anything uploaded by this channel.", placeholder: "https://www.youtube.com/@channel", label: "Channel" },
      { value: "provider", title: "All of YouTube", description: "Anything from YouTube. Use with care.", label: "Entire provider" },
    ],
    providerWarning: "Anyone allowed to request downloads could then fetch any YouTube video into your library. Prefer authorizing specific playlists or channels.",
  },
  {
    id: "jamendo",
    name: "Jamendo",
    everythingFrom: "Jamendo",
    linkError: "Paste a Jamendo track or artist link.",
    scopes: [
      { value: "track", title: "One track", description: "Only this track (a jamendo.com/track/… link).", placeholder: "https://www.jamendo.com/track/…", label: "Track" },
      { value: "channel", title: "An artist", description: "Every track by this artist (a jamendo.com/artist/… link).", placeholder: "https://www.jamendo.com/artist/…", label: "Artist" },
      { value: "provider", title: "All of Jamendo", description: "Any Jamendo track whose artist allows downloads.", label: "Entire provider" },
    ],
    providerWarning: "Anyone allowed to request downloads could then fetch any Jamendo track whose artist allows downloads. Prefer authorizing specific artists.",
    note: "Jamendo music is under Creative Commons licenses. Tracks whose artist doesn’t allow downloads are always refused, whatever is authorized.",
  },
  {
    id: "internet_archive",
    name: "Internet Archive",
    everythingFrom: "the Internet Archive",
    linkError: "Paste an archive.org/download/… file link or an archive.org/details/… item link.",
    scopes: [
      { value: "track", title: "One file", description: "Only this file (an archive.org/download/<item>/<file> link).", placeholder: "https://archive.org/download/…/…", label: "File" },
      { value: "channel", title: "An item", description: "Every audio file of this item (an archive.org/details/<item> link).", placeholder: "https://archive.org/details/…", label: "Item" },
      { value: "provider", title: "All of the Internet Archive", description: "Any item with a Creative Commons or public-domain license.", label: "Entire provider" },
    ],
    providerWarning: "Anyone allowed to request downloads could then fetch any openly licensed Internet Archive item. Prefer authorizing specific items.",
    note: "Items without a Creative Commons or public-domain license, and access-restricted items, are never downloaded.",
  },
  {
    id: "soundcloud",
    name: "SoundCloud",
    everythingFrom: "SoundCloud",
    linkError: "Paste a SoundCloud track or artist link.",
    scopes: [
      { value: "track", title: "One track", description: "Only this track (a soundcloud.com/<artist>/<track> link).", placeholder: "https://soundcloud.com/…/…", label: "Track" },
      { value: "channel", title: "An artist", description: "Every track by this artist (a soundcloud.com/<artist> link).", placeholder: "https://soundcloud.com/…", label: "Artist" },
      { value: "provider", title: "All of SoundCloud", description: "Any SoundCloud track its artist made downloadable.", label: "Entire provider" },
    ],
    providerWarning: "Anyone allowed to request downloads could then fetch any SoundCloud track its artist made downloadable. Prefer authorizing specific artists.",
    note: "Needs SoundCloud app credentials. Only tracks whose artist made them downloadable are downloaded, whatever is authorized.",
  },
  {
    id: "feeds",
    name: "Feeds",
    everythingFrom: "any feed",
    linkError: "Paste the feed’s address (RSS, Atom or podcast).",
    scopes: [
      { value: "channel", title: "A feed", description: "Paste the feed’s address: every item it lists, including new ones. Sonara reads it to check it’s a feed.", placeholder: "https://example.com/podcast.xml", label: "Feed" },
      { value: "track", title: "One item", description: "A single item, by the link Sonara shows for it in an imported feed.", placeholder: "https://example.com/podcast.xml#sonara-item=…", label: "Item" },
      { value: "provider", title: "All feeds", description: "The audio enclosures of any RSS, Atom or podcast feed.", label: "Entire provider" },
    ],
    providerWarning: "Anyone allowed to request downloads could then fetch the audio of any feed into your library. Prefer authorizing specific feeds.",
    note: "Only a feed’s audio enclosures are downloaded; nothing else on the site is fetched.",
  },
];

export function acquisitionProvider(id: string): AcquisitionProviderInfo {
  return ACQUISITION_PROVIDERS.find((p) => p.id === id) ?? ACQUISITION_PROVIDERS[0];
}

/** The scope a service starts with when it's chosen in the form. */
export function defaultScope(provider: AcquisitionProvider): SourceScope {
  return provider === "youtube" ? "playlist" : provider === "feeds" ? "channel" : "track";
}

/** The short scope name in the list: "Playlist", "Artist", "Item", "Feed", "Entire provider". */
export function scopeLabel(provider: string, scope: SourceScope | string): string {
  const info = ACQUISITION_PROVIDERS.find((p) => p.id === provider);
  const found = info?.scopes.find((s) => s.value === scope)?.label;
  if (found) return found;
  return scope === "provider" ? "Entire provider" : scope.charAt(0).toUpperCase() + scope.slice(1);
}

/** What a grant is called in the list: its label, or "All of Jamendo" for a provider-wide grant without one. */
export function sourceTitle(source: Pick<AuthorizedSource, "provider" | "scope_type" | "scope_value" | "label">): string {
  const wide = source.scope_type === "provider";
  const label = source.label?.trim();
  // The server stores the scope value ("*" for provider-wide grants) as the label when none was given.
  if (label && !(wide && (label === "*" || label === source.scope_value))) return label;
  if (wide) return ACQUISITION_PROVIDERS.find((p) => p.id === source.provider)?.scopes.find((s) => s.value === "provider")?.title ?? `All of ${providerName(source.provider)}`;
  return source.scope_value || providerName(source.provider);
}

/** "Jamendo · 12345": the service and what the grant covers (provider-wide grants cover everything). */
export function sourceDetail(source: Pick<AuthorizedSource, "provider" | "scope_type" | "scope_value">): string {
  const name = providerName(source.provider);
  return source.scope_type === "provider" || !source.scope_value || source.scope_value === "*" ? name : `${name} · ${source.scope_value}`;
}

/** A row in the acquisition status: YouTube reports yt-dlp, the others whether they can be used. */
export function providerStatusName(p: AcquisitionProviderStatus): string {
  if (p.provider === "youtube") return "YouTube (yt-dlp)";
  return p.name || providerName(p.provider);
}

/** "YouTube playlist", "Spotify playlist", "Feed". */
export function subscriptionSourceLabel(sub: Pick<Subscription, "provider" | "source_kind">): string {
  if (sub.provider === "feeds") return "Feed";
  return `${providerName(sub.provider)} ${sub.source_kind === "channel" ? "channel" : "playlist"}`;
}
