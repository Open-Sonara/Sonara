import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page, type Route } from "@playwright/test";
import { login } from "./helpers";

/**
 * Phase 36 (Sonara Quality), QU: the Quality watchlist and reviewing an upgrade candidate. The stack has no
 * authorized sources or quality profiles to find upgrades with, so the watchlist, the review queue and the decision
 * are mocked with page.route; the pages, navigation and dialogs are real. Nothing is written.
 */

const TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"];
const TRACK = "0193a2b4-0000-7000-8000-0000000000aa";
const CANDIDATE = "0193a2b4-0000-7000-8000-000000000001";

async function noSeriousViolations(page: Page, include: string) {
  await page.waitForTimeout(300);
  const result = await new AxeBuilder({ page }).withTags(TAGS).include(include).analyze();
  const blocking = result.violations.filter((v) => v.impact === "serious" || v.impact === "critical");
  expect(blocking.map((v) => `${v.id}: ${v.help}`)).toEqual([]);
}

const track = { id: TRACK, title: "Mock Night Drive", artist: "Mira Vale", primary_audio_file_id: null };

function entry(over: Record<string, unknown> = {}) {
  return {
    id: "0193a2b4-0000-7000-8000-0000000000e1",
    track_id: TRACK,
    track,
    status: "active",
    reason: "temporary_fallback",
    target_tier_rank: null,
    requested_by_id: null,
    requested_profile_id: null,
    collection_id: null,
    request_only: false,
    attempts: 2,
    empty_searches: 2,
    last_searched_at: "2026-12-01T10:00:00Z",
    next_search_at: "2026-12-03T10:00:00Z",
    failure: null,
    deferred_reason: null,
    stopped_reason: null,
    monitoring: "manual",
    upgrade_available: true,
    created_at: "2026-11-30T10:00:00Z",
    updated_at: "2026-12-01T10:00:00Z",
    ...over,
  };
}

function candidate(over: Record<string, unknown> = {}) {
  return {
    id: CANDIDATE,
    track_id: TRACK,
    track,
    watch_id: null,
    source: "provider",
    provider: "internet_archive",
    source_key: "internet_archive:track:nightdrive/night-drive-2015.flac",
    url: "https://archive.org/download/nightdrive/night-drive-2015.flac",
    title: "Mock Night Drive (2015 Remaster)",
    claimed: { codec: "flac", lossless: true, bit_depth: 24, sample_rate_hz: 96000, provider: "internet_archive", source: "archive_original" },
    match: { verdict: "review", confidence: 0.9, mastering: "different", method: "title_duration", reasons: ["It's the same performance mastered or mixed again (remastered): a person decides."], evidence: {} },
    measured: {},
    improvement: { assessed: true, eligible: true, requires_approval: true, tier: { key: "lossless", label: "Lossless", rank: 0, kind: "preferred" }, current_tier: { key: "mp3", label: "MP3", rank: 2, kind: "temporary" }, reasons: [], review_reason: "mastering_different" },
    state: "review",
    reason: "It's another mastering or mix of this recording: never replaced automatically.",
    review_reason: "mastering_different",
    rejected_permanently: false,
    decided_by_id: null,
    decided_at: null,
    audio_file_id: null,
    related_track_id: null,
    download_job_id: null,
    inbox_item_id: null,
    expires_at: null,
    created_at: "2026-12-01T10:00:00Z",
    updated_at: "2026-12-01T10:00:00Z",
    ...over,
  };
}

const job = {
  id: "0193a2b4-0000-7000-8000-0000000000f1",
  kind: "upgrade",
  state: "queued",
  step: null,
  waiting_for: null,
  track_id: TRACK,
  audio_file_id: null,
  candidate_id: CANDIDATE,
  created_by_id: null,
  progress: null,
  params: {},
  result: {},
  error: null,
  attempts: 0,
  next_attempt_at: null,
  expires_at: null,
  created_at: "2026-12-01T10:00:00Z",
  started_at: null,
  finished_at: null,
  updated_at: "2026-12-01T10:00:00Z",
};

test.describe("Sonara Quality upgrades", () => {
  test.beforeEach(async ({ page }) => {
    await login(page);
  });

  test("the watchlist lists watched recordings, today's budget, and searches one now", async ({ page }) => {
    const searched: string[] = [];
    await page.route(
      (url) => url.pathname.startsWith("/api/v1/quality/watchlist"),
      (route: Route) => route.fulfill({ json: { items: new URL(route.request().url()).searchParams.get("status") === "active" ? [entry()] : [], next_cursor: null } }),
    );
    await page.route(
      (url) => url.pathname === "/api/v1/quality/monitoring/budget",
      (route: Route) =>
        route.fulfill({
          json: { searches_left: 12, searches_per_day: 200, used_today: 188, searches_per_run: 20, monitoring_enabled: true, auto_upgrade_enabled: false, resets_at: "2026-12-05T00:00:00Z",
                  per_provider: { internet_archive: { searches_today: 3, searchable: true, blocked_until: "2026-12-04T10:15:00Z", last_outcome: "rate_limited" } } },  // prettier-ignore
        }),
    );
    await page.route(
      (url) => url.pathname === `/api/v1/tracks/${TRACK}/quality/search-upgrades`,
      (route: Route) => {
        searched.push(route.request().method());
        return route.fulfill({ status: 202, json: { job: { ...job, kind: "search" } } });
      },
    );
    await page.goto("/quality");
    await page.getByRole("navigation", { name: "Quality" }).getByRole("link", { name: "Quality watchlist" }).click();
    await expect(page).toHaveURL(/\/quality\/watchlist$/);
    const watchlist = page.getByTestId("quality-watchlist");
    await expect(watchlist.getByRole("heading", { name: "Quality watchlist" })).toBeVisible();
    await expect(page.getByTestId("search-budget")).toContainText("12 of 200 searches left today");
    await expect(page.getByTestId("search-budget")).toContainText("Internet Archive asked Sonara to slow down");
    const item = page.getByTestId("watch-entry");
    await expect(item).toHaveCount(1);
    await expect(item).toContainText("Mock Night Drive");
    await expect(item).toContainText("Temporary fallback");
    await expect(item).toContainText("Upgrade available");
    await noSeriousViolations(page, '[data-testid="quality-watchlist"]');
    await item.getByRole("button", { name: /Search now/ }).click();
    await expect.poll(() => searched).toEqual(["POST"]);
    await page.getByRole("tab", { name: "Gave up" }).click();
    await expect(page.getByText("No entries here")).toBeVisible();
  });

  test("reviewing another mastering: compared with the current file, then approved", async ({ page }) => {
    const decisions: unknown[] = [];
    let decided = false;
    await page.route(
      (url) => url.pathname === "/api/v1/quality/reviews",
      (route: Route) => route.fulfill({ json: { items: decided ? [] : [candidate()], next_cursor: null } }),
    );
    await page.route(
      (url) => url.pathname === `/api/v1/quality/reviews/${CANDIDATE}`,
      (route: Route) => {
        decisions.push(route.request().postDataJSON());
        decided = true;
        return route.fulfill({ json: { candidate: candidate({ state: "approved", review_reason: null }), job } });
      },
    );
    await page.goto("/quality/upgrades");
    await expect(page.getByTestId("available-upgrades")).toBeVisible();
    await page.getByRole("link", { name: /Review queue/ }).click();
    await expect(page).toHaveURL(/\/quality\/reviews$/);
    const item = page.getByTestId("quality-review-item");
    await expect(item).toContainText("Mock Night Drive (2015 Remaster)");
    await expect(item).toContainText("FLAC · 24-bit · 96 kHz (claimed, not measured)");
    await expect(item).toContainText("Possibly this recording · Another mastering");
    await expect(item).toContainText("never replaced automatically");
    await noSeriousViolations(page, '[data-testid="quality-reviews"]');
    await item.getByRole("button", { name: /Approve upgrade/ }).click();
    await expect.poll(() => decisions).toEqual([{ decision: "approve" }]);
    await expect(page.getByText("Nothing to review")).toBeVisible();
  });
});
