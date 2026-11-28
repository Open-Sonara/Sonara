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
      if (!p.available && p.reason) await expect(row).toContainText(p.reason);
      // A service that only needs setting up (Jamendo without its client ID) says what it needs and what it could do.
      if (!p.available && !p.reason && p.capabilities.length > 0) {
        await expect(row).toContainText("Not set up");
        if (p.requires) await expect(row.getByTestId("provider-unavailable")).toContainText(p.requires);
        if (p.terms) await expect(row).toContainText(p.terms);
      }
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
    await preview.getByLabel("Import as").fill("E2E renamed");
    await page.getByTestId("link-import-start").click();
    await expect(page).toHaveURL(/\/imports\/e2e-batch$/);
    expect(imported).toEqual({ url: "https://www.deezer.com/playlist/1", name: "E2E renamed" });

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
