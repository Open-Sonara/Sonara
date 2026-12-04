import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";
import { findAlbum, login, waitForLibrary } from "./helpers";

/**
 * Phase 35 (Sonara Collections, identity): an artist's Discography view and an album's completeness. The stack has
 * no catalog provider to fetch discographies or tracklists from, so the catalog answers are mocked with page.route;
 * the pages, filters, the missing-tracks list and the editions comparison are real. Nothing is written.
 */

const TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"];

async function noSeriousViolations(page: Page, include: string) {
  await page.waitForTimeout(300);
  const result = await new AxeBuilder({ page }).withTags(TAGS).include(include).analyze();
  const blocking = result.violations.filter((v) => v.impact === "serious" || v.impact === "critical");
  expect(blocking.map((v) => `${v.id}: ${v.help}`)).toEqual([]);
}

function release(over: Record<string, unknown>) {
  return {
    release_group_id: "g-1",
    edition_id: "e-1",
    album_id: null,
    title: "Catalog Only Album",
    artwork_url: null,
    release_date: "2003-04-01",
    year: 2003,
    category: "studio",
    primary_type: "album",
    secondary_types: [],
    edition: null,
    editions: 1,
    owned_editions: 0,
    expected: 11,
    owned: null,
    missing: null,
    completion: null,
    provisional: false,
    monitored: false,
    monitored_release: false,
    external: true,
    availability: null,
    quality: null,
    upcoming: false,
    ...over,
  };
}

async function mockDiscography(page: Page, albumId: string, title: string) {
  await page.route(/\/api\/v1\/artists\/[^/]+\/discography(\?.*)?$/, async (route) => {
    const url = new URL(route.request().url());
    const single = url.searchParams.get("release_type") === "single";
    const items = single
      ? [release({ title: "Mock Single", category: "single", expected: 2, release_group_id: "g-3" })]
      : [
          release({ title, album_id: albumId, external: false, owned: 9, missing: 1, expected: 10, completion: 90, owned_editions: 1, edition: { label: "Deluxe Edition", kinds: ["deluxe"], status: "official", country: "GB", catalog_state: "complete" } }),
          release({}),
          release({ title: "Mock Single", category: "single", expected: 2, release_group_id: "g-3" }),
        ];
    await route.fulfill({
      json: { artist: { id: "x", name: "Mock", musicbrainz_id: null }, items, next_cursor: null, refreshed_at: "2026-12-01T10:00:00Z", provisional: false, catalog_known: true, categories: { studio: 2, single: 1 }, total: items.length },
    });
  });
}

function position(n: number, owned: boolean, extra: Record<string, unknown> = {}) {
  return {
    disc_number: 1,
    position: n,
    title: owned ? `Owned Song ${n}` : `Mock Missing Song ${n}`,
    length_ms: 201_000,
    is_bonus: false,
    identity_key: `isrc:GBAYE06000${String(n).padStart(2, "0")}`,
    edition_track_id: null,
    isrc: null,
    musicbrainz_recording_id: null,
    satisfaction: owned ? "owned" : "missing",
    track_id: owned ? `t-${n}` : null,
    track: null,
    playable: true,
    match: owned ? { id: null, state: "verified", confidence: 1, method: "isrc", reviewed: false } : null,
    candidate_track_id: null,
    issues: owned ? [] : ["missing_track"],
    ...extra,
  };
}

async function mockCompleteness(page: Page, albumId: string, title: string) {
  const tracks = Array.from({ length: 15 }, (_, i) => position(i + 1, i < 12 || i === 14));
  const edition = { id: "e-1", release_group_id: "g-1", album_id: albumId, title, artist_name: "Mock", edition_label: null, edition_kinds: [], status: "official", country: "GB", release_date: "2001-05-01", barcode: null, disc_count: 1, track_count: 15, artwork_url: null, musicbrainz_release_id: null, catalog_state: "complete", refreshed_at: null, providers: ["musicbrainz"], stats: null };
  await page.route(new RegExp(`/api/v1/albums/${albumId}/completeness$`), (route) =>
    route.fulfill({
      json: { album_id: albumId, title, edition, expected: 15, owned: 13, missing: 2, unverified: 0, playable: 13, quality_fail: 0, completion: 86.67, provisional: false, computed: true, catalog_state: "complete", issues: [{ kind: "missing_track", count: 2, items: [] }], tracks, extra_tracks: [], can_fetch: false, computed_at: null },
    }),
  );
  const deluxe = { ...edition, id: "e-2", album_id: null, edition_label: "Deluxe Edition", edition_kinds: ["deluxe"], disc_count: 2, track_count: 17 };
  await page.route(new RegExp(`/api/v1/albums/${albumId}/editions$`), (route) =>
    route.fulfill({
      json: {
        album_id: albumId,
        release_group_id: "g-1",
        edition_id: "e-1",
        editions: [
          { ...edition, this_album: true },
          { ...deluxe, this_album: false },
        ],
        more: 0,
        comparison: {
          editions: [
            { ...edition, extra_discs: 0, different_order: false, exclusive: 0 },
            { ...deluxe, extra_discs: 1, different_order: false, exclusive: 2 },
          ],
          recordings: [
            { key: "a", title: "Owned Song 1", length_ms: 1, in: [{ disc_number: 1, position: 1, bonus: false, state: "owned" }, { disc_number: 1, position: 1, bonus: false, state: "owned" }], owned: true, track_id: "t-1", shared: true, exclusive_to: null, bonus: false, alternate_mastering: false, missing: false },
            { key: "b", title: "Mock Bonus Song", length_ms: 1, in: [null, { disc_number: 2, position: 1, bonus: true, state: "missing" }], owned: false, track_id: null, shared: false, exclusive_to: "e-2", bonus: true, alternate_mastering: false, missing: true },
          ],
          summary: { shared: 15, exclusive: 2, bonus: 2, alternate_masterings: 0, owned: 13, missing: 4 },
        },
      },
    }),
  );
}

test.describe("Collections: discography and album completeness", () => {
  test.beforeEach(async ({ page }) => {
    await login(page);
    await waitForLibrary(page.request, 1);
  });

  test("an artist's discography shows owned and catalog releases apart, with filters", async ({ page }) => {
    const album = await findAlbum(page.request);
    test.skip(album === null, "the library has no album");
    const detail = (await (await page.request.get(`/api/v1/albums/${album!.id}`)).json()) as { artist: { id: string } | null };
    test.skip(!detail.artist, "the album has no album artist");
    await mockDiscography(page, album!.id, album!.title);
    await page.goto(`/artists/${detail.artist!.id}`);
    await page.getByTestId("artist-tab-discography").click();
    const view = page.getByTestId("artist-discography");
    await expect(view).toBeVisible();
    const rows = view.getByTestId("discography-release");
    await expect(rows).toHaveCount(3);
    await expect(rows.nth(0)).toHaveAttribute("data-ownership", "partial");
    await expect(rows.nth(0).getByRole("link", { name: album!.title })).toHaveAttribute("href", `/albums/${album!.id}`);
    await expect(rows.nth(0)).toContainText("9 of 10 tracks");
    await expect(rows.nth(0)).toContainText("Deluxe Edition");
    await expect(rows.nth(1)).toHaveAttribute("data-ownership", "catalog");
    await expect(rows.nth(1)).toContainText("Not in your library");
    await expect(view.getByRole("list", { name: "Singles" })).toBeVisible();
    await noSeriousViolations(page, '[data-testid="artist-discography"]');

    const filtered = page.waitForRequest((r) => r.url().includes("/discography") && r.url().includes("release_type=single"));
    await page.getByTestId("discography-type").click();
    await page.getByRole("option", { name: /^Singles/ }).click();
    await filtered;
    await expect(rows).toHaveCount(1);
    await expect(rows.first()).toContainText("Mock Single");
  });

  test("an album lists exactly which tracks are missing and compares its editions", async ({ page }) => {
    const album = await findAlbum(page.request);
    test.skip(album === null, "the library has no album");
    await mockCompleteness(page, album!.id, album!.title);
    await page.goto(`/albums/${album!.id}`);
    const panel = page.getByTestId("album-completeness");
    await expect(panel.getByTestId("album-completeness-summary")).toHaveText("13 of 15 tracks · 2 missing · 86.67 %");
    await panel.getByRole("button", { name: "Show which tracks are missing" }).click();
    const missing = panel.getByTestId("album-missing").getByRole("listitem");
    await expect(missing).toHaveCount(2);
    await expect(missing.nth(0)).toContainText("Mock Missing Song 13");
    await expect(missing.nth(1)).toContainText("Mock Missing Song 14");
    await noSeriousViolations(page, '[data-testid="album-completeness"]');

    await panel.getByRole("button", { name: "Compare editions" }).click();
    const dialog = page.getByTestId("album-editions");
    await expect(dialog.getByTestId("edition-summary")).toContainText("15 shared · 2 exclusive · 2 bonus");
    await expect(dialog.getByRole("columnheader", { name: /Deluxe Edition/ })).toContainText("+1 disc");
    await noSeriousViolations(page, '[data-testid="album-editions"]');
  });
});

test.describe("Collections: albums at 360px", () => {
  test.use({ viewport: { width: 360, height: 780 } });

  test("the albums list and an album's completeness work on a phone", async ({ page }) => {
    await login(page);
    await waitForLibrary(page.request, 1);
    const album = await findAlbum(page.request);
    test.skip(album === null, "the library has no album");
    await page.route(/\/api\/v1\/library\/album-completeness(\?.*)?$/, (route) =>
      route.fulfill({
        json: {
          items: [{ album_id: album!.id, title: album!.title, artist: { id: "x", name: "Mock Artist" }, artwork_url: null, year: 2001, edition_id: "e-1", edition_label: null, catalog_state: "complete", expected: 15, owned: 13, missing: 2, completion: 86.67, provisional: false, computed_at: null }],
          next_cursor: null,
          pending: 0,
          restricted: false,
          totals: { complete: 0, incomplete: 1, unknown: 0 },
        },
      }),
    );
    await page.goto("/collections/albums");
    await expect(page.getByRole("navigation", { name: "Collections" }).getByRole("link", { name: "Albums" })).toHaveAttribute("aria-current", "page");
    const row = page.getByTestId("album-completeness-row");
    await expect(row).toContainText("13 of 15 tracks");
    const width = await page.evaluate(() => document.documentElement.scrollWidth);
    expect(width).toBeLessThanOrEqual(362);
    await noSeriousViolations(page, '[data-testid="collections-shell"]');
    await mockCompleteness(page, album!.id, album!.title);
    await row.getByRole("link", { name: album!.title }).click();
    await expect(page.getByTestId("album-completeness-summary")).toContainText("2 missing");
  });
});
