import { expect, test, type Page } from "@playwright/test";
import { login, unique } from "./helpers";

/**
 * Phase 21: external discovery, the wishlist, following, original recordings and discovery preferences. The stack
 * has no internet, so service answers are mocked; the wishlist, following and preferences use the real API and are
 * put back afterwards.
 */

async function csrf(page: Page): Promise<string> {
  return (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "";
}

const PREVIEW = "https://cdns-preview-1.dzcdn.net/stream/c-e2e-mock.mp3";

/** A remote recording MusicBrainz can link a music video to (it has an ISRC or MusicBrainz id). */
function withVideo<T extends { recording: object }>(c: T): T {
  return { ...c, recording: { ...c.recording, can_find_video: true } };
}

function candidate(id: string, section: string, title: string, artist: string, extra: Record<string, unknown> = {}) {
  return {
    id,
    section,
    seed: "Nova Lines",
    score: 0.9,
    confidence: null,
    reasons: [{ code: "similar_artist", text: `Similar to Nova Lines, whom you play often.` }],
    providers: ["deezer"],
    status: "new",
    related_track_id: null,
    local_track: null,
    wishlisted: false,
    recording: {
      id: `rec-${id}`,
      title,
      artists: [artist],
      album: "Mock Album",
      duration_ms: 201_000,
      release_year: 2026,
      explicit: false,
      artwork_url: null,
      preview_url: PREVIEW,
      genres: ["Synthwave"],
      links: [{ provider: "deezer", name: "Deezer", url: "https://www.deezer.com/track/1" }],
      local_track_id: null,
    },
    ...extra,
  };
}

const NO_LASTFM = {
  items: [
    { id: "deezer", name: "Deezer", discovery: true, enabled: true, offers: ["similar artists", "top tracks"], reason: null },
    { id: "lastfm", name: "Last.fm", discovery: true, enabled: false, offers: ["tag charts"], reason: "Needs a Last.fm API key (Settings → Integrations → API keys)." },
    { id: "spotify", name: "Spotify", discovery: false, enabled: true, offers: [], reason: "Spotify is used for playlists and metadata only." },
  ],
  signals: { languages: false, eras: false, similar_songs: false, moods: false, periods: true },
};

test.describe("external discovery", () => {
  test("Discover tells library shelves from service suggestions, with reasons, sources, previews and feedback", async ({ page }) => {
    await login(page);
    const local = ((await (await page.request.get("/api/v1/tracks?limit=1&sort=title")).json()) as { items: Record<string, unknown>[] }).items[0];
    const feedback: unknown[] = [];
    const hidden = new Set<string>(); // artists hidden through feedback, left out like the server does
    await page.route("**/api/v1/discover/external", (route) =>
      route.fulfill({
        json: {
          generated_at: new Date().toISOString(),
          enabled: true,
          sources: [
            { id: "deezer", name: "Deezer" },
            { id: "lastfm", name: "Last.fm" },
          ],
          sections: [
            { id: "because:nova", section: "because", seed: "Nova Lines", title: "Because you play Nova Lines", subtitle: "From artists like the ones you play.", items: [candidate("c1", "because", "Mock Horizon", "Mock Band")].filter((i) => !hidden.has(i.recording.artists[0])) },
            {
              id: "artists_like",
              section: "artists_like",
              seed: null,
              title: "",
              subtitle: "",
              items: [candidate("c2", "artists_like", "Mock Owned", "Mock Artist", { local_track: local, recording: { ...candidate("c2", "artists_like", "Mock Owned", "Mock Artist").recording, preview_url: null, local_track_id: local.id } })],
            },
          ],
        },
      }),
    );
    await page.route("**/api/v1/discover/external/feedback", (route) => {
      if (route.request().method() !== "POST") return route.fallback();
      const body = route.request().postDataJSON() as { subject: string; key: string; action: string };
      feedback.push(body);
      if (body.subject === "artist" && body.action === "hide") hidden.add(body.key);
      return route.fulfill({ status: 204, body: "" });
    });
    await page.route("**/api/v1/discover/external/refresh", (route) => route.fulfill({ status: 202, json: { queued: false } }));
    await page.route("**/api/v1/discover/external/sources", (route) => route.fulfill({ json: NO_LASTFM }));

    await page.goto("/discover");
    // Sections this server can't make say why.
    await expect(page.getByTestId("external-missing-sections")).toContainText("They need Last.fm");
    await expect(page.getByRole("heading", { level: 2, name: "In your library" })).toBeVisible();
    await expect(page.getByRole("heading", { level: 2, name: "New to you · from Deezer, Last.fm" })).toBeVisible();
    await expect(page.getByRole("heading", { level: 3, name: "Because you play Nova Lines" })).toBeVisible();
    await expect(page.getByRole("heading", { level: 3, name: "Artists you might like" })).toBeVisible();

    const remote = page.getByTestId("candidate-card").filter({ hasText: "Mock Horizon" });
    await expect(remote).toContainText("Not in your library");
    await expect(remote.getByTestId("candidate-reason")).toHaveText("Similar to Nova Lines, whom you play often.");
    await remote.getByRole("button", { name: "Why “Mock Horizon”?" }).click();
    const why = page.getByTestId("candidate-why");
    await expect(why).toContainText("Similar to Nova Lines");
    await expect(why.getByRole("link", { name: "Deezer" })).toHaveAttribute("href", "https://www.deezer.com/track/1");
    await page.keyboard.press("Escape");

    // The owned one links the library and offers no download.
    const owned = page.getByTestId("candidate-card").filter({ hasText: "Mock Owned" });
    await expect(owned.getByRole("link", { name: "In your library" })).toHaveAttribute("href", `/tracks/${local.id}`);
    await expect(owned.getByRole("button", { name: /Preview/ })).toHaveCount(0);
    await owned.getByRole("button", { name: "More for Mock Owned" }).click();
    await expect(page.getByRole("menuitem", { name: "Request it" })).toHaveCount(0);
    await expect(page.getByRole("menuitem", { name: "Follow Mock Artist" })).toBeVisible();
    await page.keyboard.press("Escape");

    // The preview plays the service's clip in a plain audio element.
    await remote.getByRole("button", { name: "Preview Mock Horizon" }).click();
    await expect(page.locator("audio[data-testid=preview-audio]")).toHaveAttribute("src", PREVIEW);

    // Feedback is sent (and the card goes away when it should): like, more, hide genre, hide artist.
    await remote.getByRole("button", { name: "More for Mock Horizon" }).click();
    await page.getByRole("menuitem", { name: "Like", exact: true }).click();
    await expect.poll(() => feedback.length).toBe(1);
    expect(feedback[0]).toMatchObject({ subject: "recording", key: "rec-c1", action: "like" });
    await remote.getByRole("button", { name: "More for Mock Horizon" }).click();
    await page.getByRole("menuitem", { name: "More like this" }).click();
    await expect.poll(() => feedback.length).toBe(2);
    expect(feedback[1]).toMatchObject({ subject: "recording", key: "rec-c1", action: "more" });
    await remote.getByRole("button", { name: "More for Mock Horizon" }).click();
    await page.getByRole("menuitem", { name: "Hide the genre Synthwave" }).click();
    await expect.poll(() => feedback.length).toBe(3);
    expect(feedback[2]).toMatchObject({ subject: "genre", key: "Synthwave", action: "hide" });
    await remote.getByRole("button", { name: "More for Mock Horizon" }).click();
    await page.getByRole("menuitem", { name: "Hide Mock Band" }).click();
    await expect.poll(() => feedback.length).toBe(4);
    expect(feedback[3]).toMatchObject({ subject: "artist", key: "Mock Band", action: "hide" });
    await expect(remote).toHaveCount(0);

    // Refreshing too soon says so.
    await page.getByRole("button", { name: "Refresh" }).last().click();
    await expect(page.getByText("They were refreshed a few minutes ago")).toBeVisible();
  });

  test("a suggestion goes into a playlist as a reference, and a remote recording's music video plays embedded", async ({ page }) => {
    await login(page);
    const headers = { "X-CSRF-Token": await csrf(page) };
    const name = unique("E2E refs");
    const playlist = (await (await page.request.post("/api/v1/playlists", { data: { name }, headers })).json()) as { id: string };
    const added: unknown[] = [];
    try {
      await page.route("**/api/v1/discover/external", (route) =>
        route.fulfill({
          json: {
            generated_at: new Date().toISOString(),
            enabled: true,
            sources: [{ id: "deezer", name: "Deezer" }],
            sections: [{ id: "new_for_you", section: "new_for_you", seed: null, title: "New Music for You", subtitle: "", items: [withVideo(candidate("v1", "new_for_you", "Mock Video Song", "Mock Band", {}))] }],
          },
        }),
      );
      await page.route("**/api/v1/discover/external/recordings/rec-v1/videos", (route) =>
        route.fulfill({ json: { items: [{ source: "youtube", video_id: "aaaaaaaaaaa", url: "https://www.youtube.com/watch?v=aaaaaaaaaaa", embed_url: "https://www.youtube-nocookie.com/embed/aaaaaaaaaaa" }], reason: null } }),
      );
      await page.route(`**/api/v1/playlists/${playlist.id}/external-entries`, (route) => {
        added.push(route.request().postDataJSON());
        return route.fulfill({ status: 201, json: { entry_id: "e1", in_library: false, playlist_id: playlist.id } });
      });
      await page.goto("/discover");
      const card = page.getByTestId("candidate-card").filter({ hasText: "Mock Video Song" });
      // The library shelves above load after the suggestions and push the card down; a menu opened before that
      // follows its button below the fold. Open it once the page has settled.
      await page.waitForLoadState("networkidle").catch(() => undefined);
      await expect(async () => {
        await page.keyboard.press("Escape");
        await card.scrollIntoViewIfNeeded();
        await card.getByRole("button", { name: "More for Mock Video Song" }).click();
        await page.getByRole("menuitem", { name: "Add to playlist" }).click({ timeout: 3_000 });
      }).toPass({ timeout: 20_000 });
      await page.getByRole("menuitem", { name }).click();
      await expect.poll(() => added.length).toBe(1);
      expect(added[0]).toMatchObject({ recording_id: "rec-v1" });
      await expect(page.getByText(`Added to “${name}”. It shows as not in your library until the music arrives.`)).toBeVisible();
      await card.getByRole("button", { name: "More for Mock Video Song" }).click();
      await page.getByRole("menuitem", { name: "Find the music video" }).click();
      await expect(page.getByTestId("recording-video-embed")).toHaveAttribute("src", /youtube-nocookie\.com\/embed\/aaaaaaaaaaa/);
    } finally {
      await page.request.delete(`/api/v1/playlists/${playlist.id}`, { headers });
    }
  });

  test("wishlist: add by hand, find a source (unavailable offline), dismiss, restore and delete", async ({ page }) => {
    await login(page);
    const headers = { "X-CSRF-Token": await csrf(page) };
    const title = unique("E2E wish");
    try {
      await page.goto("/wishlist");
      const add = page.getByTestId("wishlist-add");
      await add.getByLabel("Title").fill(title);
      await add.getByLabel("Artists").fill("Nobody Real");
      await add.getByRole("button", { name: "Add" }).click();
      const entry = page.getByTestId("wishlist-entry").filter({ hasText: title });
      await expect(entry).toContainText("Interested");
      await expect(entry).toContainText("Added by you");
      await entry.getByRole("button", { name: "Find source" }).click();
      // The search runs in the background: the entry says it is searching until the worker is done.
      await expect(entry).toContainText(/Searching|Unavailable/);
      await expect(entry).toContainText("Unavailable", { timeout: 45_000 });
      await entry.getByRole("button", { name: `Dismiss ${title}` }).click();
      const dismissed = page.getByRole("list", { name: "Dismissed" }).getByTestId("wishlist-entry").filter({ hasText: title });
      await expect(dismissed).toContainText("Dismissed");
      await dismissed.getByRole("button", { name: "Restore" }).click();
      await expect(page.getByRole("list", { name: "Wishlist" }).getByTestId("wishlist-entry").filter({ hasText: title })).toContainText("Interested");
      await page.getByRole("list", { name: "Wishlist" }).getByTestId("wishlist-entry").filter({ hasText: title }).getByRole("button", { name: `Delete ${title}` }).click();
      await page.getByRole("alertdialog").getByRole("button", { name: "Delete" }).click();
      await expect(page.getByTestId("wishlist-entry").filter({ hasText: title })).toHaveCount(0);
    } finally {
      const left = ((await (await page.request.get("/api/v1/me/wishlist")).json()) as { items: { id: string; title: string }[] }).items;
      for (const e of left.filter((x) => x.title === title)) await page.request.delete(`/api/v1/me/wishlist/${e.id}`, { headers });
    }
  });

  test("follow an artist from their page and unfollow in Settings → Discovery", async ({ page }) => {
    await login(page);
    const headers = { "X-CSRF-Token": await csrf(page) };
    const artist = ((await (await page.request.get("/api/v1/artists?limit=1")).json()) as { items: { id: string; name: string }[] }).items[0];
    try {
      await page.goto(`/artists/${artist.id}`);
      await page.getByTestId("follow-artist").click();
      await expect(page.getByTestId("follow-artist")).toHaveText(/Following/);
      await expect(page.getByTestId("follow-artist")).toHaveAttribute("aria-pressed", "true");
      await page.goto("/settings/discovery");
      const followed = page.getByTestId("followed-artists");
      await expect(followed).toContainText(artist.name);
      await followed.getByRole("button", { name: `Unfollow ${artist.name}` }).click();
      await expect(page.getByText("You don’t follow anyone yet.")).toBeVisible();
    } finally {
      const left = ((await (await page.request.get("/api/v1/me/following")).json()) as { items: { id: string; artist_id: string | null }[] }).items;
      for (const f of left.filter((x) => x.artist_id === artist.id)) await page.request.delete(`/api/v1/me/following/${f.id}`, { headers });
    }
  });

  test("the Original Recording card for a missing original, with a candidate from a service", async ({ page }) => {
    await login(page);
    const track = ((await (await page.request.get("/api/v1/tracks?limit=1&sort=title")).json()) as { items: { id: string; title: string }[] }).items[0];
    const cand = { ...candidate("o1", "original", "Real Original", "First Artist"), confidence: 0.9, related_track_id: track.id };
    const missing = { status: "missing", title: "Real Original", artist: "First Artist", original_track: null, mode: "wishlist", candidates: [cand], wishlist: null };
    const actions: unknown[] = [];
    await page.route(`**/api/v1/tracks/${track.id}/original`, (route) => route.fulfill({ json: missing }));
    await page.route(`**/api/v1/tracks/${track.id}/original/action`, (route) => {
      actions.push(route.request().postDataJSON());
      return route.fulfill({
        json: { ...missing, candidates: [{ ...cand, wishlisted: true }], wishlist: { id: "w1", title: "Real Original", artists: ["First Artist"], album: null, duration_ms: null, status: "interested", origin: "original", source_url: null, message: null, note: null, download_job_id: null, recording: cand.recording, track: null, related_track_id: track.id, created_at: new Date().toISOString(), resolved_at: null } },
      });
    });
    await page.goto(`/tracks/${track.id}`);
    const card = page.getByTestId("original-missing");
    await expect(card).toContainText("Real Original by First Artist isn’t in your library.");
    await expect(card.getByTestId("original-mode")).toHaveText("Originals: added to your wishlist automatically.");
    const row = card.getByTestId("original-candidate");
    await expect(row).toContainText("Likely match");
    await expect(row).toContainText("Deezer");
    await row.getByTestId("original-preview").click();
    await expect(page.locator("audio[data-testid=preview-audio]")).toHaveAttribute("src", PREVIEW);
    await row.getByRole("button", { name: "Wishlist" }).click();
    await expect.poll(() => actions.length).toBe(1);
    expect(actions[0]).toMatchObject({ action: "wishlist", candidate_id: "o1" });
    await expect(card).toContainText("On your wishlist");
    await expect(row.getByRole("button", { name: "Wishlist" })).toHaveCount(0);
  });

  test("Settings → Discovery: preferences are checked, saved and restored to the defaults", async ({ page }) => {
    await login(page);
    const headers = { "X-CSRF-Token": await csrf(page) };
    const before = await (await page.request.get("/api/v1/me/discovery-preferences")).json();
    await page.route("**/api/v1/discover/external/sources", (route) => route.fulfill({ json: NO_LASTFM }));
    try {
      await page.goto("/settings/discovery");
      const form = page.getByTestId("discovery-preferences");
      // Only services that can suggest music are offered; languages are off without a source for them.
      await expect(form.getByRole("checkbox", { name: /Deezer/ })).toBeVisible();
      await expect(form.getByRole("checkbox", { name: /Spotify/ })).toHaveCount(0);
      await form.getByText("Why other services aren’t listed").click();
      await expect(form.getByTestId("discovery-sources-unavailable")).toContainText("metadata only");
      await expect(form.getByLabel("Add to languages")).toBeDisabled();
      await expect(form).toContainText("Not available: no enabled source can find music by language.");
      await form.getByRole("switch", { name: "Only show music I don’t have" }).click();
      await form.getByLabel("Add to genres").fill("Synthwave");
      await form.getByLabel("Add to genres").press("Enter");
      await expect(form.getByRole("button", { name: "Remove Synthwave" })).toBeVisible();
      await form.getByLabel("Originals of Nightcore").click();
      await page.getByRole("option", { name: "Wishlist", exact: true }).click();
      await form.getByLabel(/Minimum confidence to act automatically/).fill("0.4");
      await form.getByRole("button", { name: "Save", exact: true }).click();
      await expect(form).toContainText("From 0.5 to 1.");
      await form.getByLabel(/Minimum confidence to act automatically/).fill("0.9");
      await form.getByRole("button", { name: "Save", exact: true }).click();
      await expect(page.getByText("Discovery preferences saved.")).toBeVisible();
      const saved = await (await page.request.get("/api/v1/me/discovery-preferences")).json();
      expect(saved).toMatchObject({ exclude_owned: false, min_confidence: 0.9, original_overrides: { nightcore: "wishlist" }, interests: { genres: ["Synthwave"] } });
      await page.getByRole("button", { name: "Restore defaults" }).click();
      await expect.poll(async () => (await (await page.request.get("/api/v1/me/discovery-preferences")).json()).exclude_owned).toBe(true);
    } finally {
      await page.request.put("/api/v1/me/discovery-preferences", { data: before, headers });
    }
  });
});
