import { describe, expect, it } from "vitest";
import { capabilityLabel, isConfigurable, limitedNote, linkError, providerName, requiresText, searchableProviders, setupReason, unavailableReason } from "@/lib/services/services";
import type { MusicProvider } from "@/lib/api/types";
import { ApiError } from "@/lib/api/errors";
import { ACQUISITION_PROVIDERS, acquisitionProvider, defaultScope, providerStatusName, scopeLabel, sourceDetail, sourceTitle, subscriptionSourceLabel } from "./sources";

describe("authorized sources per service", () => {
  it("offers each service the scopes its links can have, always with a provider-wide grant", () => {
    const scopes = Object.fromEntries(ACQUISITION_PROVIDERS.map((p) => [p.id, p.scopes.map((s) => s.value)]));
    expect(scopes).toEqual({
      youtube: ["video", "playlist", "channel", "provider"],
      jamendo: ["track", "channel", "provider"],
      internet_archive: ["track", "channel", "provider"],
      soundcloud: ["track", "channel", "provider"],
      feeds: ["channel", "track", "provider"],
    });
    expect(defaultScope("youtube")).toBe("playlist");
    expect(defaultScope("jamendo")).toBe("track");
    expect(defaultScope("feeds")).toBe("channel");
    expect(acquisitionProvider("nope").id).toBe("youtube");
  });

  it("explains what each scope means", () => {
    expect(scopeLabel("jamendo", "channel")).toBe("Artist");
    expect(scopeLabel("internet_archive", "track")).toBe("File");
    expect(scopeLabel("internet_archive", "channel")).toBe("Item");
    expect(scopeLabel("feeds", "channel")).toBe("Feed");
    expect(scopeLabel("soundcloud", "channel")).toBe("Artist");
    expect(acquisitionProvider("soundcloud").scopes.find((s) => s.value === "provider")?.title).toBe("All of SoundCloud");
    expect(scopeLabel("youtube", "video")).toBe("Video");
    expect(scopeLabel("youtube", "provider")).toBe("Entire provider");
    expect(scopeLabel("mod_x", "track")).toBe("Track");
    expect(acquisitionProvider("jamendo").scopes.find((s) => s.value === "provider")?.title).toBe("All of Jamendo");
    expect(acquisitionProvider("feeds").everythingFrom).toBe("any feed");
  });

  it("names grants in the list, also provider-wide ones the server labelled *", () => {
    expect(sourceTitle({ provider: "jamendo", scope_type: "provider", scope_value: "*", label: "*" })).toBe("All of Jamendo");
    expect(sourceTitle({ provider: "youtube", scope_type: "provider", scope_value: "*", label: "" })).toBe("All of YouTube");
    expect(sourceTitle({ provider: "feeds", scope_type: "provider", scope_value: "*", label: "Podcasts we trust" })).toBe("Podcasts we trust");
    expect(sourceTitle({ provider: "internet_archive", scope_type: "channel", scope_value: "gd1977", label: "gd1977" })).toBe("gd1977");
    expect(sourceTitle({ provider: "jamendo", scope_type: "track", scope_value: "123", label: "" })).toBe("123");
    expect(sourceDetail({ provider: "jamendo", scope_type: "provider", scope_value: "*" })).toBe("Jamendo");
    expect(sourceDetail({ provider: "internet_archive", scope_type: "channel", scope_value: "gd1977" })).toBe("Internet Archive · gd1977");
  });

  it("names providers in the acquisition status and subscriptions", () => {
    expect(providerStatusName({ provider: "youtube", status: "ok" })).toBe("YouTube (yt-dlp)");
    expect(providerStatusName({ provider: "jamendo", name: "Jamendo", available: false })).toBe("Jamendo");
    expect(providerStatusName({ provider: "internet_archive" })).toBe("Internet Archive");
    expect(subscriptionSourceLabel({ provider: "feeds", source_kind: "channel" })).toBe("Feed");
    expect(subscriptionSourceLabel({ provider: "youtube", source_kind: "channel" })).toBe("YouTube channel");
    expect(subscriptionSourceLabel({ provider: "spotify", source_kind: "playlist" })).toBe("Spotify playlist");
  });
});

describe("music services", () => {
  const provider = { available: false, capabilities: ["track_search"], reason: null, requires: "a free client ID from developer.jamendo.com, added in Settings → Integrations → API keys" };

  it("names the new services", () => {
    expect(providerName("jamendo")).toBe("Jamendo");
    expect(providerName("internet_archive")).toBe("Internet Archive");
    expect(providerName("feeds")).toBe("Feeds");
    expect(providerName("tidal")).toBe("TIDAL");
    expect(providerName("soundcloud")).toBe("SoundCloud");
    expect(providerName("mod_radio")).toBe("Mod radio");
    expect(capabilityLabel("authorized_acquisition")).toBe("Authorized acquisition");
    expect(capabilityLabel("album_search")).toBe("Album search");
  });

  it("tells a service that needs setting up from one this build doesn't offer", () => {
    expect(isConfigurable(provider)).toBe(true);
    expect(isConfigurable({ available: false, capabilities: [] })).toBe(false);
    expect(isConfigurable({ available: true, capabilities: ["track_search"] })).toBe(false);
    expect(unavailableReason(provider)).toBe("Needs a free client ID from developer.jamendo.com, added in Settings → Integrations → API keys");
    expect(unavailableReason({ reason: "Qobuz has no public API for third-party applications.", requires: null })).toBe("Qobuz has no public API for third-party applications.");
    expect(unavailableReason({ reason: null, requires: null })).toBe("Not available in this build.");
  });

  it("mentions feeds when a link isn't recognized", () => {
    const message = linkError(new ApiError({ status: 422, code: "integration_unrecognized", message: "x" })).message;
    expect(message).toContain("doesn’t look like a link");
    expect(message).toContain("feed");
  });
});

describe("services that need setting up or are limited (TIDAL, SoundCloud)", () => {
  const provider = (over: Partial<MusicProvider>): MusicProvider => ({
    id: "x",
    name: "X",
    description: "",
    available: true,
    enabled: true,
    capabilities: [],
    requires: null,
    terms: "",
    health: {},
    reason: null,
    ...over,
  });

  it("says what a service needs without repeating “Not set up”", () => {
    expect(setupReason({ reason: "Not set up: needs app credentials from developer.tidal.com, added in Settings → Integrations → API keys", requires: "x" })).toBe(
      "Needs app credentials from developer.tidal.com, added in Settings → Integrations → API keys",
    );
    expect(setupReason({ reason: "Not set up: needs a Jamendo client ID (Settings → Integrations → API keys)", requires: null })).toBe(
      "Needs a Jamendo client ID (Settings → Integrations → API keys)",
    );
    expect(setupReason({ reason: null, requires: "SONARA_JAMENDO_CLIENT_ID" })).toBe("Needs SONARA_JAMENDO_CLIENT_ID");
    expect(setupReason({ reason: "Something else.", requires: null })).toBe("Something else.");
  });

  it("explains SoundCloud without app credentials from its capabilities", () => {
    const limited = provider({ id: "soundcloud", capabilities: ["artwork", "catalog_metadata"], requires: "For search, playlists and downloads: app credentials, added in Settings → Integrations → API keys (an app registered at developers.soundcloud.com, which needs SoundCloud Artist Pro)" });
    expect(limitedNote(limited)).toMatch(/single track links/);
    // With its credentials (now addable on the website) it searches, and isn't limited any more: its `requires` stays.
    expect(limitedNote({ ...limited, capabilities: ["artwork", "catalog_metadata", "track_search", "playlist_import"] })).toBeNull();
    expect(limitedNote({ ...limited, id: "other", capabilities: ["track_search"] })).toBe("Works with what it has now; more needs setting up.");
    expect(limitedNote({ ...limited, requires: null })).toBeNull();
    expect(limitedNote({ ...limited, available: false })).toBeNull();
    expect(limitedNote(provider({ requires: "yt-dlp (included in the Docker image)" }))).toBeNull();
    expect(requiresText("For search, playlists and downloads: app credentials, added in Settings → Integrations → API keys (an app registered at developers.soundcloud.com, which needs SoundCloud Artist Pro)")).toBe("For search, playlists and downloads: app credentials, added in Settings → Integrations → API keys (an app registered at developers.soundcloud.com, which needs SoundCloud Artist Pro)");
    expect(requiresText("yt-dlp")).toBe("Needs: yt-dlp");
  });

  it("offers TIDAL and SoundCloud catalog search only once they can search", () => {
    const list = [
      provider({ id: "tidal", available: false, capabilities: ["track_search"] }),
      provider({ id: "soundcloud", capabilities: ["artwork", "catalog_metadata"] }),
      provider({ id: "deezer", capabilities: ["track_search"] }),
      provider({ id: "spotify", capabilities: ["track_search"] }),
    ];
    expect(searchableProviders(list).map((p) => p.id)).toEqual(["deezer"]);
    expect(searchableProviders([provider({ id: "tidal", capabilities: ["track_search"] }), provider({ id: "soundcloud", capabilities: ["track_search"] })]).map((p) => p.id)).toEqual(["tidal", "soundcloud"]);
  });
});
