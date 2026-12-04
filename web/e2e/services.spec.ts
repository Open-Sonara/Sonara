import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page, type Route } from "@playwright/test";
import { findAlbum, login } from "./helpers";

/** Phase 15: music services. The stack can't reach Deezer and friends, so link previews are answered here. */

const json = (route: Route, body: unknown, status = 200) => route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });

async function firstTrack(page: Page) {
  return ((await (await page.request.get("/api/v1/tracks?limit=1&sort=title")).json()) as { items: { id: string; title: string }[] }).items[0];
}

test.describe("music services", () => {
  test.beforeEach(async ({ page }) => {
    await login(page);
  });

  test("Settings → Integrations lists every service with what it can do, and why some aren't available", async ({ page }) => {
    const providers = (
      (await (await page.request.get("/api/v1/integrations/providers")).json()) as {
        items: { id: string; name: string; available: boolean; reason: string | null; requires: string | null; capabilities: string[]; terms: string }[];
      }
    ).items;
    await page.goto("/settings/integrations");
    const list = page.getByTestId("music-services");
    await expect(list.getByTestId("music-provider")).toHaveCount(providers.length);
    for (const p of providers) {
      const row = list.getByTestId("music-provider").filter({ hasText: p.name }).first();
      // A service that only needs setting up (Jamendo or TIDAL without credentials) says what it needs and what it could do.
      if (!p.available && p.capabilities.length > 0) {
        await expect(row).toContainText("Not set up");
        if (p.requires) await expect(row.getByTestId("provider-unavailable")).toContainText(p.requires);
        if (p.terms) await expect(row).toContainText(p.terms);
        // Their keys are added on this page (administrators): the button goes to the service's keys under API keys.
        if (p.id === "jamendo" || p.id === "tidal") {
          await expect(row.getByRole("link", { name: `Add ${p.name} API keys` })).toHaveAttribute("href", `/settings/integrations#service-keys-${p.id}`);
        }
      } else if (!p.available && p.reason) {
        await expect(row).toContainText(p.reason);
      }
    }
    // Phase 24: SoundCloud without app credentials only describes single track links (oEmbed).
    const soundcloud = providers.find((p) => p.id === "soundcloud" && p.available);
    if (soundcloud && !soundcloud.capabilities.includes("track_search")) {
      const row = list.getByTestId("music-provider").filter({ hasText: soundcloud.name }).first();
      await expect(row).toContainText("Limited");
      await expect(row.getByTestId("provider-limited")).toContainText("single track links");
      await expect(row.getByRole("list", { name: `What ${soundcloud.name} can do` }).getByRole("listitem")).toHaveText(soundcloud.capabilities.map((c) => (c === "artwork" ? "Artwork" : "Catalog metadata")));
      if (soundcloud.requires) await expect(row).toContainText(soundcloud.requires);
      await expect(row.getByRole("link", { name: "Add SoundCloud API keys" })).toHaveAttribute("href", "/settings/integrations#service-keys-soundcloud");
    }
    // Phase 23: the Internet Archive and feeds, with their capabilities in plain words.
    for (const id of ["internet_archive", "feeds"]) {
      const p = providers.find((x) => x.id === id && x.available);
      if (p) await expect(list.getByTestId("music-provider").filter({ hasText: p.name }).first()).toContainText("Authorized acquisition");
    }
    const deezer = providers.find((p) => p.id === "deezer" && p.available);
    if (deezer) {
      const row = list.getByTestId("music-provider").filter({ hasText: deezer.name }).first();
      await expect(row.getByRole("switch")).toBeVisible();
      await expect(row.getByRole("button", { name: `Check ${deezer.name} now` })).toBeVisible();
      await expect(row).toContainText("Previews");
    }
  });

  test("TIDAL: without credentials the card says what the server needs, with no Connect button", async ({ page }) => {
    const status = (await (await page.request.get("/api/v1/integrations/tidal")).json()) as { configured: boolean; redirect_uri: string };
    test.skip(status.configured, "This server has TIDAL credentials.");
    await page.goto("/settings/integrations?settings=tidal");
    const card = page.locator("#tidal-account");
    await expect(card.getByTestId("tidal-account-state")).toContainText("TIDAL isn’t set up on this server.");
    // Administrators add the app's client ID and secret right here (nothing is saved by this test).
    const keys = card.getByTestId("service-keys-tidal");
    await expect(keys.getByRole("heading", { name: "TIDAL" })).toBeVisible();
    await expect(keys.getByLabel("Client secret")).toHaveAttribute("type", "password");
    await expect(keys.getByRole("button", { name: "Save TIDAL keys" })).toBeDisabled();
    await expect(card.getByRole("button", { name: /Connect TIDAL/ })).toHaveCount(0);
    // Administrators see the address the TIDAL app must list.
    await expect(card.getByTestId("tidal-redirect")).toContainText(status.redirect_uri);
    await page.goto("/imports");
    await expect(page.getByTestId("link-import-hint")).toContainText("TIDAL");
  });

  test("TIDAL connected (answered here): your playlists import through the link import, and the callback is handled", async ({ page }) => {
    let connected = false;
    let imported: unknown = null;
    let completed: unknown = null;
    const status = () => ({
      configured: true,
      redirect_uri: "https://music.example/api/v1/integrations/tidal/callback",
      connected,
      account: connected ? { display_name: "E2E Listener", external_user_id: "123", status: "connected", last_error: null } : null,
      scopes: ["playlists.read", "user.read"],
    });
    await page.route("**/api/v1/integrations/tidal", (route) => (route.request().method() === "GET" ? json(route, status()) : route.fallback()));
    await page.route("**/api/v1/integrations/tidal/complete", (route) => {
      completed = route.request().postDataJSON();
      connected = true;
      return json(route, status());
    });
    await page.route("**/api/v1/integrations/tidal/playlists", (route) =>
      json(route, { items: [{ id: "p1", name: "E2E Night Drive", description: "Private mix", track_count: 12, image_url: null, url: "https://tidal.com/browse/playlist/0f1e2d3c-1111-2222-3333-444455556666" }] }),
    );
    await page.route("**/api/v1/integrations/import", (route) => {
      imported = route.request().postDataJSON();
      return json(route, { batch_id: "e2e-tidal-batch", name: "E2E Night Drive", source_type: "tidal", total: 12 }, 201);
    });
    await page.route("**/api/v1/imports/e2e-tidal-batch**", (route) => json(route, { error: { code: "not_found", message: "Not found." } }, 404));

    // Not connected yet: Connect, and the paste fallback for a callback that didn't load. TIDAL's settings open from its row.
    await page.goto("/settings/integrations");
    await page.getByTestId("music-services").getByRole("button", { name: "TIDAL settings" }).click();
    const card = page.locator("#tidal-account");
    await expect(card.getByTestId("tidal-connect")).toHaveText(/Connect TIDAL/);
    await card.getByRole("button", { name: /TIDAL sent you to a page that didn’t load/ }).click();
    const paste = card.getByTestId("tidal-paste");
    await paste.getByLabel("Address of the page that didn’t load").fill("https://music.example/api/v1/integrations/tidal/callback?state=abc");
    await paste.getByRole("button", { name: "Finish connecting" }).click();
    await expect(paste).toContainText("sign-in details");
    await paste.getByLabel("Address of the page that didn’t load").fill("https://music.example/api/v1/integrations/tidal/callback?code=xyz&state=abc");
    await paste.getByRole("button", { name: "Finish connecting" }).click();
    await expect.poll(() => completed).toEqual({ url: "https://music.example/api/v1/integrations/tidal/callback?code=xyz&state=abc" });

    // Connected: the playlists, imported as a normal playlist import.
    await expect(card.getByTestId("tidal-account-state")).toContainText("Signed in as E2E Listener");
    const row = card.getByTestId("tidal-playlist");
    await expect(row).toContainText("E2E Night Drive");
    await expect(row).toContainText("12 tracks · Private mix");
    await row.getByRole("button", { name: "Import E2E Night Drive" }).click();
    await expect.poll(() => imported).toEqual({ url: "https://tidal.com/browse/playlist/0f1e2d3c-1111-2222-3333-444455556666", after_match: "match" });
    await expect(page).toHaveURL(/\/imports\/e2e-tidal-batch$/);

    // The OAuth callback's return: connected, or an error with the reason.
    await page.goto("/settings/integrations?tidal=connected");
    await expect(page.getByText("TIDAL connected")).toBeVisible();
    await expect(page).toHaveURL(/\/settings\/integrations$/);
    await page.goto("/settings/integrations?tidal=error&message=Access%20was%20denied");
    await expect(page.locator("#tidal-account")).toContainText("TIDAL didn’t connect: Access was denied");
  });

  test("TIDAL playlists already imported are hidden until shown, and link to their playlist or unfinished import", async ({ page }) => {
    await page.route("**/api/v1/integrations/tidal", (route) =>
      route.request().method() === "GET"
        ? json(route, {
            configured: true,
            redirect_uri: "https://music.example/api/v1/integrations/tidal/callback",
            connected: true,
            account: { display_name: "E2E Listener", external_user_id: "123", status: "connected", last_error: null },
            scopes: ["playlists.read", "user.read"],
          })
        : route.fallback(),
    );
    const playlist = (id: string, name: string, in_sonara: unknown) => ({ id, name, description: "", track_count: 8, image_url: null, url: `https://tidal.com/browse/playlist/${id}`, in_sonara });
    await page.route("**/api/v1/integrations/tidal/playlists", (route) =>
      json(route, {
        items: [
          playlist("p1", "E2E Imported Mix", { status: "imported", name: "E2E Imported Mix (Sonara)", playlist_id: "00000000-0000-4000-8000-000000000001", import_id: "00000000-0000-4000-8000-000000000002", subscription_id: null }),
          playlist("p2", "E2E Half Done", { status: "importing", name: "E2E Half Done", playlist_id: null, import_id: "00000000-0000-4000-8000-000000000003", subscription_id: null }),
          playlist("p3", "E2E Still New", null),
        ],
      }),
    );

    await page.goto("/settings/integrations?settings=tidal");
    const card = page.locator("#tidal-account");
    const rows = card.getByTestId("tidal-playlist");
    await expect(rows).toHaveCount(1);
    await expect(rows.first()).toContainText("E2E Still New");
    const toggle = card.getByRole("switch", { name: "Show imported playlists (2)" });
    await expect(toggle).not.toBeChecked();

    await toggle.click();
    await expect(rows).toHaveCount(3);
    const imported = rows.filter({ hasText: "E2E Imported Mix (Sonara)" });
    await expect(imported.getByTestId("in-sonara")).toHaveText("Imported as E2E Imported Mix (Sonara)");
    await expect(imported.getByRole("link", { name: "E2E Imported Mix (Sonara)" })).toHaveAttribute("href", "/playlists/00000000-0000-4000-8000-000000000001");
    await expect(imported.getByRole("button", { name: "Import again E2E Imported Mix" })).toBeEnabled();
    const halfDone = rows.filter({ hasText: "Import not finished" });
    await expect(halfDone.getByRole("link", { name: "E2E Half Done", exact: true })).toHaveAttribute("href", "/imports/00000000-0000-4000-8000-000000000003");
    const blocking = (await new AxeBuilder({ page }).include('[data-testid="tidal-playlists"]').withTags(["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"]).analyze()).violations.filter(
      (v) => v.impact === "serious" || v.impact === "critical",
    );
    expect(blocking).toEqual([]);

    await toggle.click();
    await expect(rows).toHaveCount(1);
  });

  test("a pasted link is previewed with its matches and imported; errors are explained", async ({ page }) => {
    // The real server: a link nobody recognizes.
    await page.goto("/imports");
    await page.getByTestId("link-import-url").fill("https://example.com/not-music");
    await page.getByTestId("link-import-preview").click();
    await expect(page.getByTestId("link-import-error")).toContainText("doesn’t look like a link");

    const track = await firstTrack(page);
    const item = (title: string, status: string, trackId: string | null, preview: string | null) => ({
      track: { provider: "deezer", id: title, title, artists: ["E2E Artist"], album: "E2E Album", duration_ms: 200_000, isrc: null, explicit: false, release_year: 2020, url: null, artwork_url: null, preview_url: preview },
      match: { status, track_id: trackId, score: status === "matched" ? 1 : 0.6, identifier: null },
    });
    let imported: unknown = null;
    await page.route("**/api/v1/integrations/resolve", (route) => {
      const url = (route.request().postDataJSON() as { url: string }).url;
      if (url.includes("spotify")) return json(route, { error: { code: "integration_auth_required", message: "x", details: { provider: "spotify", reason: "auth_required" } } }, 409);
      return json(route, {
        provider: "deezer",
        kind: "playlist",
        id: "1",
        url,
        name: "E2E mix",
        owner: "Someone",
        artwork_url: null,
        total: 3,
        shown: 3,
        counts: { matched: 1, review: 1, unmatched: 1 },
        items: [item(track.title, "matched", track.id, null), item("Close call", "review", null, null), item("Elsewhere", "unmatched", null, "https://cdns-preview.dzcdn.net/stream/e2e.mp3")],
        importable: true,
      });
    });
    await page.route("**/api/v1/integrations/import", (route) => {
      imported = route.request().postDataJSON();
      return json(route, { batch_id: "e2e-batch", name: "E2E mix", source_type: "deezer", total: 3 }, 201);
    });
    await page.getByTestId("link-import-url").fill("https://www.deezer.com/playlist/1");
    await page.getByTestId("link-import-preview").click();
    const preview = page.getByTestId("link-preview");
    await expect(preview).toContainText("Deezer · playlist");
    await expect(page.getByTestId("link-preview-summary")).toHaveText("1 in your library · 1 to review · 1 not found");
    const rows = preview.getByTestId("link-preview-track");
    await expect(rows.nth(0)).toContainText("In your library");
    await expect(rows.nth(0).getByRole("button", { name: "Show" })).toBeVisible();
    await expect(rows.nth(1)).toContainText("Needs review");
    await expect(rows.nth(2).getByLabel("Preview of Elsewhere")).toHaveAttribute("preload", "none");
    // A playlist a subscription can't follow is imported once, with the choice of what to do with missing tracks.
    await expect(page.getByTestId("link-subscribe-offer")).toHaveCount(0);
    await preview.getByRole("radio", { name: /Look for the missing tracks/ }).click();
    await preview.getByLabel("Import as").fill("E2E renamed");
    await page.getByTestId("link-import-start").click();
    await expect(page).toHaveURL(/\/imports\/e2e-batch$/);
    expect(imported).toEqual({ url: "https://www.deezer.com/playlist/1", name: "E2E renamed", after_match: "find" });

    await page.goto("/imports");
    await page.getByTestId("link-import-url").fill("https://open.spotify.com/playlist/abc");
    await page.getByTestId("link-import-preview").click();
    await expect(page.getByTestId("link-import-error")).toContainText("Spotify needs your connected account");
    await expect(page.getByTestId("link-import-error").getByRole("link", { name: "Open Settings → Integrations" })).toBeVisible();
  });

  test("a track's identifiers come from the server", async ({ page }) => {
    const album = await findAlbum(page.request, 1);
    test.skip(!album, "Needs an album.");
    await page.goto(`/albums/${album!.id}`);
    const row = page.getByTestId("track-row").first();
    const title = ((await row.getAttribute("aria-label")) ?? "").split(" by ")[0];
    const trackId = ((await (await page.request.get(`/api/v1/tracks?album_id=${album!.id}&limit=50`)).json()) as { items: { id: string; title: string }[] }).items.find((t) => t.title === title)!.id;
    const ids = (await (await page.request.get(`/api/v1/tracks/${trackId}/identifiers`)).json()) as { isrc: string | null; fingerprinted: boolean };
    await row.getByRole("button", { name: `More actions for ${title}` }).click();
    await page.getByRole("menuitem", { name: "Identifiers…" }).click();
    const panel = page.getByTestId("track-identifiers");
    await expect(panel).toContainText(ids.isrc ?? "—");
    await expect(panel).toContainText(ids.fingerprinted ? "Fingerprinted" : "Not fingerprinted yet");
  });
});
