import { expect, test, type Page, type Route } from "@playwright/test";
import AxeBuilder from "@axe-core/playwright";
import { login } from "./helpers";

/**
 * Phase 33 (§48.8): duplicate groups say which class they are (a quality variant, a different mastering…), groups with
 * different confirmed versions or songs carry a warning (automatic and bulk merges leave them alone), and the merge
 * dialog says what moves, recording data included. The duplicates API is stubbed with `page.route`, since a test
 * stack has no such groups to show.
 */

const now = new Date().toISOString();

function track(id: string, title: string, codec: string, lossless: boolean, bitrate: number) {
  return {
    id,
    title,
    artists: [{ id: `artist-${id}`, name: "Aurora Field" }],
    album: null,
    album_artist: null,
    duration_ms: 241_000,
    track_number: null,
    disc_number: null,
    year: 2021,
    explicit: null,
    version_tags: [],
    artwork_url: null,
    stream_url: `/api/v1/tracks/${id}/stream`,
    added_at: now,
    format: { codec, container: codec, bitrate_kbps: bitrate, sample_rate_hz: 44_100, bit_depth: lossless ? 16 : null, channels: 2, lossless, size_bytes: 1_000_000, playability: "native" },
  };
}

const flac = track("00000000-0000-4000-8000-000000000001", "Northern Light", "flac", true, 900);
const mp3 = track("00000000-0000-4000-8000-000000000002", "Northern Light", "mp3", false, 128);
const tideA = track("00000000-0000-4000-8000-000000000003", "Tide", "mp3", false, 320);
const tideB = track("00000000-0000-4000-8000-000000000004", "Tide", "mp3", false, 320);
const warning = "“Northern Light” and “Northern Light” have different confirmed version types (Live; Acoustic).";

const quality = {
  id: "10000000-0000-4000-8000-000000000001",
  kind: "identical",
  tier: 2,
  duplicate_class: "quality_variant",
  status: "open",
  resolution: null,
  confidence: 0.99,
  suggested_keep_track_id: flac.id,
  members: [
    { track: flac, reasons: ["fingerprint"], similarity: 0.99, file_count: 1 },
    { track: mp3, reasons: ["fingerprint"], similarity: 0.99, file_count: 1 },
  ],
  warnings: [warning],
  created_at: now,
  resolved_at: null,
};

const mastering = {
  id: "10000000-0000-4000-8000-000000000002",
  kind: "related",
  tier: 4,
  duplicate_class: "mastering",
  status: "open",
  resolution: null,
  confidence: 0.98,
  suggested_keep_track_id: tideA.id,
  members: [
    { track: tideA, reasons: ["fingerprint", "mastering"], similarity: 0.98, file_count: 1 },
    { track: tideB, reasons: ["fingerprint", "mastering"], similarity: 0.98, file_count: 1 },
  ],
  warnings: [],
  created_at: now,
  resolved_at: null,
};

async function stub(page: Page, resolved: unknown[]) {
  await page.route(/\/api\/v1\/library\/duplicates(\?.*)?$/, (route: Route) => {
    const url = new URL(route.request().url());
    const tier = url.searchParams.get("tier");
    const items = url.searchParams.get("status") === "resolved" ? [] : tier === "4" ? [mastering] : tier ? [] : [quality];
    return route.fulfill({ json: { items, total: items.length, tiers: { "1": 0, "2": 1, "3": 0, "4": 1 } } });
  });
  await page.route(/\/api\/v1\/library\/duplicates\/[^/]+\/resolve$/, async (route: Route) => {
    resolved.push(route.request().postDataJSON());
    return route.fulfill({
      json: { group: { ...quality, status: "resolved", resolution: "merged" }, kept_track_id: flac.id, merged: 1, warnings: [warning], dropped_links: 1, files_moved_to_trash: 0, files_left_in_place: 0, backup_problem: null },
    });
  });
}

test.describe("duplicate classes", () => {
  test.beforeEach(async ({ page }) => {
    await login(page);
  });

  test("groups say what they are, warn before merging different versions, and say what a merge moves", async ({ page }) => {
    const resolved: unknown[] = [];
    await stub(page, resolved);
    await page.goto("/library/duplicates");
    const group = page.getByTestId("duplicate-group").first();
    await expect(group.getByTestId("duplicate-class")).toContainText("Quality variants.");
    await expect(group.getByTestId("duplicate-warnings")).toContainText("automatic merges leave this group alone");
    await expect(group.getByTestId("duplicate-warnings")).toContainText(warning);

    // Bulk merges leave a group with a warning out.
    await group.getByTestId("duplicate-select").check();
    await expect(page.getByTestId("duplicate-selection").getByRole("button", { name: /Keep suggested copies/ })).toBeDisabled();
    await group.getByTestId("duplicate-select").uncheck();

    await group.getByRole("button", { name: /Resolve/ }).click();
    const dialog = page.getByTestId("merge-duplicates");
    await expect(dialog.getByRole("alert").filter({ hasText: warning })).toBeVisible();
    await expect(dialog.getByTestId("merge-effects")).toContainText("version types, credits and links to songs and other recordings move to it");
    await expect(dialog.getByTestId("merge-effects")).toContainText("nothing is deleted");
    const axe = await new AxeBuilder({ page }).include('[data-testid="merge-duplicates"]').analyze();
    expect(axe.violations).toEqual([]);
    await dialog.getByRole("button", { name: "Keep this copy" }).click();
    await expect(page.locator("[data-sonner-toast]").filter({ hasText: "1 confirmed link was not carried over" })).toBeVisible();
    expect(resolved).toEqual([expect.objectContaining({ action: "merge", keep_track_id: flac.id })]);
  });

  test("differently mastered copies are related recordings: explained and only dismissed", async ({ page }) => {
    await stub(page, []);
    await page.goto("/library/duplicates?tier=4");
    const group = page.getByTestId("duplicate-group").first();
    await expect(group.getByTestId("duplicate-class")).toContainText("Different masterings.");
    await expect(group.getByTestId("duplicate-class")).toContainText("Never merged");
    await expect(group).toContainText("Mastered differently (loudness, dynamics or peak)");
    await expect(group.getByRole("button", { name: "Dismiss" })).toBeVisible();
    await expect(group.getByRole("button", { name: /Resolve/ })).toHaveCount(0);
  });

  test("an album keeps a release a merge folded into another album's track, marked as such", async ({ page }) => {
    const albumId = "20000000-0000-4000-8000-000000000001";
    const kept = { ...flac, album: { id: "20000000-0000-4000-8000-000000000002", title: "Skies" } };
    await page.route(new RegExp(`/api/v1/albums/${albumId}$`), (route: Route) =>
      route.fulfill({
        json: {
          id: albumId,
          title: "Skies (Deluxe)",
          artist: { id: "artist-1", name: "Aurora Field" },
          year: 2021,
          album_type: "album",
          compilation: false,
          track_count: 1,
          duration_ms: kept.duration_ms,
          artwork_url: null,
          added_at: now,
          release_date: null,
          label: null,
          total_discs: 1,
          artwork_colors: null,
          tracks: [],
          appearances: [{ track: kept, disc_number: 1, track_number: 4, source: "merge" }],
        },
      }),
    );
    await page.goto(`/albums/${albumId}`);
    const also = page.getByTestId("album-appearances");
    await expect(also.getByRole("heading", { name: "Also on this album" })).toBeVisible();
    await expect(also).toContainText("merging duplicates kept them here");
    await expect(also.getByRole("listitem").first()).toContainText("Northern Light");
    await expect(also.getByRole("listitem").first()).toContainText("Skies");
    await expect(page.getByText("0 tracks and 1 from other albums", { exact: false })).toBeVisible();
  });
});
