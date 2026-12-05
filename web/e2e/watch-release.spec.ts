import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";
import { findAlbum, login, waitForLibrary } from "./helpers";

/**
 * Phase 37 (Sonara Watch, release intelligence): an album's release status in its Watch panel and an artist's
 * releases. The stack has no catalog provider to announce releases, so `/watch/releases` answers are mocked with
 * page.route; the panels, words, filters and links are real. Nothing is written.
 */

const TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"];

async function noSeriousViolations(page: Page, include: string) {
  await page.waitForTimeout(300);
  const result = await new AxeBuilder({ page }).withTags(TAGS).include(include).analyze();
  const blocking = result.violations.filter((v) => v.impact === "serious" || v.impact === "critical");
  expect(blocking.map((v) => `${v.id}: ${v.help}`)).toEqual([]);
}

function summary(over: Record<string, unknown> = {}) {
  return {
    release_group_id: "g-1",
    title: "Mock Aurora",
    artist_name: "Mock",
    artist_id: null,
    musicbrainz_artist_id: null,
    musicbrainz_release_group_id: null,
    primary_type: "album",
    secondary_types: [],
    date: "2027-06-02",
    date_precision: "day",
    date_confidence: "conflicting",
    release_timezone: null,
    lifecycle: "delayed",
    lifecycle_changed_at: "2026-12-01T10:00:00Z",
    announced_at: "2026-11-01T10:00:00Z",
    released_at: null,
    checked_at: "2026-12-01T10:00:00Z",
    genres: [],
    album_id: null,
    artwork_url: null,
    followed: true,
    monitored: true,
    owned: false,
    ...over,
  };
}

function detail(albumId: string) {
  return {
    summary: summary({ album_id: albumId }),
    editions: [],
    sources: [
      { provider: "musicbrainz", kind: "release_group", external_id: "mb-1", state: "ok", edition_id: null, checked_at: "2026-12-01T10:00:00Z", date: "2027-06-02" },
      { provider: "deezer", kind: "release", external_id: "1", state: "ok", edition_id: null, checked_at: "2026-12-01T10:00:00Z", date: "2027-07" },
    ],
    date_history: [{ observed_at: "2026-12-01T10:00:00Z", provider: "musicbrainz", edition_id: null, old_value: "2027-05-22", new_value: "2027-06-02", old_precision: "day", new_precision: "day", confidence: "catalog" }],
    changes: [],
    tracks: [
      { position: 1, disc: 1, title: "Mock First Light", recording_mbid: null, available_since: "2026-11-20", owned_track_id: null, missing_recording_id: null, state: "released" },
      { position: 2, disc: 1, title: "Mock Dusk", recording_mbid: null, available_since: null, owned_track_id: null, missing_recording_id: null, state: "upcoming" },
    ],
    completion: { owned: 0, released: 1, total: 2, partial: true, edition_id: "e-1" },
    collection_id: null,
    acquisition: null,
    quality: null,
    storage: null,
    regions: [{ region: "GB", state: "scheduled", available_from: "2027-06-02", providers: ["musicbrainz"], edition_ids: ["e-1"], preferred: true }],
  };
}

test.describe("Watch: release status and an artist's releases", () => {
  test.beforeEach(async ({ page }) => {
    await login(page);
    await waitForLibrary(page.request, 1);
  });

  test("an album's Watch panel shows the release's status, date, sources and which tracks are out", async ({ page }) => {
    const album = await findAlbum(page.request);
    test.skip(album === null, "the library has no album");
    await page.route(/\/api\/v1\/watch\/releases\?.*album_id=/, (route) => route.fulfill({ json: { items: [summary({ album_id: album!.id })], next_cursor: null } }));
    await page.route(/\/api\/v1\/watch\/releases\/g-1$/, (route) => route.fulfill({ json: detail(album!.id) }));
    await page.goto(`/albums/${album!.id}`);
    const panel = page.getByTestId("release-lifecycle");
    await expect(panel).toBeVisible();
    await expect(panel.getByTestId("release-lifecycle-date")).toHaveText("Expected 2 June 2027");
    await expect(panel).toContainText("Delayed");
    await expect(panel).toContainText("Sources disagree");
    await expect(panel.getByTestId("release-lifecycle-completion")).toContainText("1 of 2 tracks out · 0 owned");
    await expect(panel.getByRole("link", { name: "Release page" })).toHaveAttribute("href", "/watch/releases/g-1");
    await expect(panel.getByTestId("release-lifecycle-tracks")).toContainText("Not out yet");
    await panel.getByText("What each source says", { exact: true }).click();
    await expect(panel.getByTestId("release-lifecycle-sources")).toContainText("July 2027");
    await panel.getByText("History", { exact: true }).click();
    await expect(panel.getByTestId("release-lifecycle-history")).toContainText("22 May 2027 → 2 June 2027 (MusicBrainz)");
    await noSeriousViolations(page, '[data-testid="release-watch"]');
  });

  test("an artist's Watch panel lists their releases and filters them by type", async ({ page }) => {
    const album = await findAlbum(page.request);
    test.skip(album === null, "the library has no album");
    const info = (await (await page.request.get(`/api/v1/albums/${album!.id}`)).json()) as { artist: { id: string } | null };
    test.skip(!info.artist, "the album has no album artist");
    await page.route(/\/api\/v1\/watch\/releases\?.*artist_id=/, async (route) => {
      const single = new URL(route.request().url()).searchParams.get("primary_type") === "single";
      const items = single
        ? [summary({ release_group_id: "g-3", title: "Mock Single", primary_type: "single", date: "2026-11-20", date_confidence: "catalog", lifecycle: "available" })]
        : [summary(), summary({ release_group_id: "g-2", title: "Mock Older", date: "2019", date_precision: "year", date_confidence: "catalog", lifecycle: "available" })];
      await route.fulfill({ json: { items, next_cursor: null } });
    });
    await page.goto(`/artists/${info.artist!.id}`);
    const panel = page.getByTestId("artist-watch");
    const rows = panel.getByTestId("watch-release-row");
    await expect(rows).toHaveCount(2);
    await expect(rows.nth(0).getByRole("link", { name: "Mock Aurora" })).toHaveAttribute("href", "/watch/releases/g-1");
    await expect(rows.nth(1).getByTestId("watch-release-date")).toHaveText("Released 2019");
    await noSeriousViolations(page, '[data-testid="artist-watch"]');

    const filtered = page.waitForRequest((r) => r.url().includes("/watch/releases") && r.url().includes("primary_type=single"));
    await panel.getByRole("combobox", { name: "Type" }).click();
    await page.getByRole("option", { name: "Singles" }).click();
    await filtered;
    await expect(rows).toHaveCount(1);
    await expect(rows.first()).toContainText("Mock Single");
  });
});
