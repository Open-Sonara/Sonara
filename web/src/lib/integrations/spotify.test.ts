import { describe, expect, it } from "vitest";
import { ApiError } from "@/lib/api/errors";
import { CANDIDATE_VERDICT_LABELS, candidateExplanation, candidateMeta, candidateVerdict } from "@/lib/imports/find";
import { validateSubscriptionForm } from "@/lib/subscriptions/format";
import {
  MONITOR_RESTRICTION,
  isSpotifyLink,
  isSpotifyPlaylistLink,
  playlistOwnerLabel,
  playlistRestriction,
  spotifyAccountState,
  spotifyCallbackResult,
  spotifyErrorMessage,
  spotifyPlaylistId,
  validateCallbackAddress,
  validateClientId,
  validateRedirectUri,
} from "./spotify";

describe("Spotify link detection", () => {
  it("recognises playlist links and URIs", () => {
    expect(spotifyPlaylistId("https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M")).toBe("37i9dQZF1DXcBWIGoYBM5M");
    expect(spotifyPlaylistId("https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M?si=abc123")).toBe("37i9dQZF1DXcBWIGoYBM5M");
    expect(spotifyPlaylistId("https://open.spotify.com/intl-de/playlist/37i9dQZF1DXcBWIGoYBM5M")).toBe("37i9dQZF1DXcBWIGoYBM5M");
    expect(spotifyPlaylistId("  spotify:playlist:37i9dQZF1DXcBWIGoYBM5M ")).toBe("37i9dQZF1DXcBWIGoYBM5M");
    expect(isSpotifyPlaylistLink("https://open.spotify.com/album/1A2GTWGtFfWp7KSQTwWOyo")).toBe(false);
    expect(isSpotifyPlaylistLink("https://www.youtube.com/playlist?list=PL123")).toBe(false);
    expect(isSpotifyPlaylistLink("https://evil.example/open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M")).toBe(false);
  });

  it("tells Spotify links from others", () => {
    expect(isSpotifyLink("https://open.spotify.com/track/abc")).toBe(true);
    expect(isSpotifyLink("spotify:track:abc")).toBe(true);
    expect(isSpotifyLink("https://music.youtube.com/playlist?list=PL1")).toBe(false);
    expect(isSpotifyLink("not a url")).toBe(false);
  });
});

describe("OAuth callback query", () => {
  it("reads success and error results", () => {
    expect(spotifyCallbackResult(new URLSearchParams("spotify=connected"))).toEqual({ kind: "connected" });
    expect(spotifyCallbackResult(new URLSearchParams("spotify=error&message=access_denied"))).toEqual({ kind: "error", message: "access_denied" });
    expect(spotifyCallbackResult(new URLSearchParams("spotify=error"))).toMatchObject({ kind: "error" });
    expect(spotifyCallbackResult(new URLSearchParams("tab=x"))).toBeNull();
  });
});

describe("pasted callback address", () => {
  it("needs Spotify's code and state", () => {
    expect(validateCallbackAddress("")).toMatch(/Paste the address/);
    expect(validateCallbackAddress("127.0.0.1:8080/cb")).toMatch(/full address/);
    expect(validateCallbackAddress("http://127.0.0.1:8080/api/v1/integrations/spotify/callback")).toMatch(/sign-in details/);
    expect(validateCallbackAddress("http://127.0.0.1:8080/api/v1/integrations/spotify/callback?code=abc&state=xyz")).toBeNull();
    expect(validateCallbackAddress("http://127.0.0.1:8080/api/v1/integrations/spotify/callback?error=access_denied&state=xyz")).toBeNull();
  });
});

describe("Spotify error messages", () => {
  it("prefers the field explanation", () => {
    const notConnected = new ApiError({
      status: 422,
      code: "validation_error",
      message: "Validation failed",
      details: { fields: { spotify: ["connect your Spotify account first (Settings → Integrations)"] } },
    });
    expect(spotifyErrorMessage(notConnected, "x")).toBe("Connect your Spotify account first (Settings → Integrations)");
    const expired = new ApiError({ status: 400, code: "bad_request", message: "This Spotify sign-in link has expired. Start again." });
    expect(spotifyErrorMessage(expired, "x")).toBe("This Spotify sign-in link has expired. Start again.");
    expect(spotifyErrorMessage(null, "Fallback")).toBe("Fallback");
  });
});

describe("Spotify app settings validation", () => {
  it("validates the client ID", () => {
    expect(validateClientId("")).toBeNull();
    expect(validateClientId("0123456789ABCDEF0123456789abcdef")).toBeNull();
    expect(validateClientId("abc")).toMatch(/32 hexadecimal/);
    expect(validateClientId("g123456789abcdef0123456789abcdef")).toMatch(/32 hexadecimal/);
  });

  it("validates the redirect URI", () => {
    expect(validateRedirectUri("")).toBeNull();
    expect(validateRedirectUri("https://music.example.com/api/v1/integrations/spotify/callback")).toBeNull();
    expect(validateRedirectUri("http://127.0.0.1:8080/api/v1/integrations/spotify/callback")).toBeNull();
    expect(validateRedirectUri("http://[::1]:8080/cb")).toBeNull();
    expect(validateRedirectUri("http://music.local/cb")).toMatch(/https:\/\//);
    expect(validateRedirectUri("music.example.com")).toMatch(/full address/);
  });
});

describe("account state and playlists", () => {
  const account = { display_name: "Zoey", external_user_id: "zoey", status: "connected" as const, last_error: null };
  it("derives the account state", () => {
    expect(spotifyAccountState({ configured: false, connected: false, account: null })).toBe("not_configured");
    expect(spotifyAccountState({ configured: true, connected: false, account: null })).toBe("disconnected");
    expect(spotifyAccountState({ configured: true, connected: true, account })).toBe("connected");
    expect(spotifyAccountState({ configured: true, connected: true, account: { ...account, status: "error", last_error: "revoked" } })).toBe("error");
  });

  it("explains restricted playlists and owners", () => {
    expect(playlistRestriction({ can_monitor: true })).toBeNull();
    expect(playlistRestriction({ can_monitor: false })).toBe(MONITOR_RESTRICTION);
    expect(playlistOwnerLabel({ is_owner: true, collaborative: false, owner_name: "Zoey" })).toBe("Yours");
    expect(playlistOwnerLabel({ is_owner: false, collaborative: true, owner_name: "Sam" })).toBe("Collaborative · by Sam");
    expect(playlistOwnerLabel({ is_owner: false, collaborative: false, owner_name: null })).toBe("By someone else");
  });
});

describe("candidate display and subscription links", () => {
  it("describes a YouTube candidate", () => {
    expect(candidateMeta({ channel: "Nova Lines - Topic", artist: "Nova Lines", duration_s: 221 }, 220_000)).toBe("Nova Lines - Topic · 3:41 (imported 3:40)");
    expect(candidateMeta({ channel: null, artist: null, duration_s: null }, null)).toBe("No details");
    expect(candidateMeta({ channel: null, artist: "Kestrel", duration_s: 200 }, 199_000, "Spotify")).toBe("Kestrel · 3:20 (Spotify 3:19)");
  });

  it("explains a candidate in one line and labels its strength", () => {
    const factors = { title: 1, artist: 0.82, album: 0.5, duration_delta_s: 4.2, version_mismatch: ["live"] };
    expect(candidateExplanation(factors, { hasAlbum: false, hasDuration: true })).toBe(
      "Title exact match · Artist 82% similar · Duration 4 s longer · Different version",
    );
    expect(candidateExplanation(null, { hasAlbum: true, hasDuration: true })).toBe("");
    expect(CANDIDATE_VERDICT_LABELS[candidateVerdict(96)]).toBe("Strong match");
    expect(CANDIDATE_VERDICT_LABELS[candidateVerdict(85)]).toBe("Possible match");
    expect(CANDIDATE_VERDICT_LABELS[candidateVerdict(60)]).toBe("Weak match");
  });

  it("accepts Spotify playlist links for subscriptions", () => {
    const base = { schedule: "daily" as const, cron: "", min_duration_s: null, max_duration_s: null, max_entries: 500 };
    expect(validateSubscriptionForm({ ...base, url: "https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M" }, { requireUrl: true })).toEqual({});
    expect(validateSubscriptionForm({ ...base, url: "https://open.spotify.com/album/1A2GTWGtFfWp7KSQTwWOyo" }, { requireUrl: true })).toHaveProperty("url");
  });
});
