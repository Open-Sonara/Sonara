import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";
import { login } from "./helpers";

/**
 * Phase 38 (Sonara Migration), MC: what follows a migration on its job page. Follow-up automation shows what was held
 * back and replays it only to the chosen workflows. Imported monitoring stays paused until someone starts it, with
 * request estimates and limits. Quality analysis of the imported audio is asked for here too. Checked at desktop and
 * phone widths, with axe. The job page lists these under "What to do next", with links to each panel. The job and
 * every endpoint of it the page reads are mocked (the stack has no finished migration to show); a request for one
 * that isn't fails the test.
 */

const TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"];
const JOB = "0193a2b4-0000-7000-8000-00000000e2e1";
const W1 = "0193a2b4-0000-7000-8000-00000000e2a1";
const W2 = "0193a2b4-0000-7000-8000-00000000e2a2";

const JOB_VIEW = {
  id: JOB,
  kind: "import",
  state: "completed",
  step: null,
  waiting_for: null,
  plan_id: null,
  source_id: null,
  owner_id: null,
  counters: { deferred: { "track.liked": 5, "artist.followed": 2 } },
  preview_at: "2026-12-06T09:00:00Z",
  preview_expires_at: null,
  approved_at: "2026-12-06T09:05:00Z",
  approved_by_id: null,
  started_at: "2026-12-06T09:05:00Z",
  finished_at: "2026-12-06T09:20:00Z",
  created_at: "2026-12-06T09:00:00Z",
  error: null,
  automation_policy: { mode: "defer" },
  open_reviews: 0,
  rollback_of_id: null,
  followup_reviewed_at: null,
  stages: [],
};

const FOLLOWUP = {
  job_id: JOB,
  state: "completed",
  policy: "defer",
  finished: true,
  reviewed_at: null,
  can_review: true,
  events: { stored: 7, pending: 7, replayed: 0, not_kept: 0, deferred: { "track.liked": 5, "artist.followed": 2 }, suppressed: {} },
  event_types: [
    { event_type: "track.liked", label: "Liked tracks", pending: 5, people: 1 },
    { event_type: "artist.followed", label: "Followed artists", pending: 2, people: 1 },
  ],
  workflows: [
    { id: W1, name: "Liked to playlist", scope: "personal", owner_id: null, event_types: ["track.liked"], events: 5, can_approve: true, acquires: false, replicates: false, monitors: false, notifies: true, destructive: false },
    { id: W2, name: "Followed to download", scope: "system", owner_id: null, event_types: ["artist.followed"], events: 2, can_approve: true, acquires: true, replicates: false, monitors: false, notifies: false, destructive: false },
  ],
  monitoring: { artists: 3, subscriptions: 1 },
  replay_limit: 500,
  max_deferred: 10000,
};

const MONITORING = {
  job_id: JOB,
  can_activate: true,
  monitoring_enabled: true,
  unavailable_reason: null,
  items: { artists: 3, releases: 0, collections: 0, targets: 0, subscriptions: 1, profiles: 0 },
  requests: { first_checks: 4, per_week: 4, per_day: 1, daily_budget: 5000, used_today: 0, estimate: true },
  stagger: { window_hours: 84, per_call: 200, refresh_interval_hours: 168 },
  limits: [],
  acquisition: { automatic: false, acquiring: 0, note: "Automatic acquisition stays off for imported monitoring." },
  profiles: [],
  monitored_artists: 0,
};

async function noSeriousViolations(page: Page, include: string) {
  await page.waitForTimeout(300);
  const result = await new AxeBuilder({ page }).withTags(TAGS).include(include).analyze();
  const blocking = result.violations.filter((v) => v.impact === "serious" || v.impact === "critical");
  expect(blocking.map((v) => `${v.id}: ${v.help}`)).toEqual([]);
}

const METRICS = {
  job_id: JOB,
  kind: "import",
  state: "completed",
  step: null,
  waiting_for: null,
  plan: null,
  source: null,
  media_mode: null,
  current: null,
  progress: { fraction: 1, processed: 7, expected: 7, categories_done: 2, categories_total: 2 },
  processed: 7,
  imported: 7,
  matched: 7,
  merged: 0,
  skipped: 0,
  duplicates_prevented: 0,
  failed: 0,
  review: 0,
  bytes: 0,
  speed: null,
  remaining: { records: 0, bytes: null, categories: 0 },
  eta_seconds: null,
  eta_at: null,
  eta_reason: null,
  quotas: [],
  categories: [],
  created_at: JOB_VIEW.created_at,
  started_at: JOB_VIEW.started_at,
  finished_at: JOB_VIEW.finished_at,
  preview_expires_at: null,
  error: null,
};

const REPORT = {
  job: JOB_VIEW,
  report: { version: 1, state: "completed", kind: "import", outcome: "completed", final: true, summary: ["5 liked tracks and 2 followed artists imported."], source: null, categories: [], totals: { imported: 7 } },
  journal: {},
};

/** The job's endpoints the page reads; anything else under the job is answered 404 and listed in the returned array. */
async function mockJob(page: Page): Promise<string[]> {
  const unmocked: string[] = [];
  // registered first, so the routes below (which Playwright tries last-registered first) take precedence
  await page.route(`**/api/v1/migration/jobs/${JOB}/**`, (route) => {
    unmocked.push(`${route.request().method()} ${new URL(route.request().url()).pathname}`);
    return route.fulfill({ status: 404, json: { error: { code: "not_found", message: "Not mocked in this spec." } } });
  });
  await page.route(`**/api/v1/migration/jobs/${JOB}`, (route) => route.fulfill({ json: JOB_VIEW }));
  await page.route(`**/api/v1/migration/jobs/${JOB}/metrics`, (route) => route.fulfill({ json: METRICS }));
  await page.route(`**/api/v1/migration/jobs/${JOB}/report`, (route) => route.fulfill({ json: REPORT }));
  await page.route(`**/api/v1/migration/jobs/${JOB}/followup`, (route) =>
    route.request().method() === "POST"
      ? route.fulfill({ json: { job_id: JOB, replayed: 5, remaining: 0, discarded: 2, workflow_ids: [W1], event_types: ["track.liked"], followup_reviewed_at: "2026-12-06T09:30:00Z" } })
      : route.fulfill({ json: FOLLOWUP }),
  );
  await page.route(`**/api/v1/migration/jobs/${JOB}/monitoring`, (route) =>
    route.request().method() === "POST"
      ? route.fulfill({
          json: { job_id: JOB, activated: { artists: 3, releases: 0, targets: 0, subscriptions: 0, collections: 0 }, limited: 0, failed: [], remaining: 0, window_hours: 84, first_check_at: null, last_check_at: null },
        })
      : route.fulfill({ json: MONITORING }),
  );
  await page.route(`**/api/v1/migration/jobs/${JOB}/quality-analysis`, (route) =>
    route.fulfill({ status: 202, json: { job_id: JOB, requested: 4, analysis: { requested: 4, files: 4, last_requested_at: "2026-12-06T09:31:00Z", after: null } } }),
  );
  return unmocked;
}

test.describe("Migration follow-up and imported monitoring", () => {
  let unmocked: string[] = [];

  test.beforeEach(async ({ page }) => {
    await login(page);
    unmocked = await mockJob(page);
  });

  test.afterEach(() => {
    expect(unmocked, "every request the job page makes is mocked").toEqual([]);
  });

  test("says what to do next and shows the job's parts in order", async ({ page }) => {
    await page.goto(`/migration/jobs/${JOB}`);
    const next = page.getByRole("region", { name: "What to do next" });
    await expect(next.getByTestId("next-followup")).toHaveText(/^7 events were held back while importing: choose the workflows that receive them\./);
    await expect(next.getByTestId("next-monitoring")).toHaveText(/^Imported monitoring waits, paused: 3 monitored artists, 1 playlist subscription\./);
    await expect(next.getByTestId("next-reviews")).toHaveCount(0);
    await expect(next.getByRole("link", { name: "Review the follow-up" })).toHaveAttribute("href", "#part-follow-up-automation");
    await expect(next.getByRole("link", { name: "Start it when you’re ready" })).toHaveAttribute("href", "#part-imported-monitoring");
    await noSeriousViolations(page, '[data-testid="job-next-steps"]');

    await expect(page.getByTestId("migration-report")).toContainText("5 liked tracks and 2 followed artists imported.");
    await expect(page.getByTestId("migration-monitoring")).toBeVisible();
    // no audio files and no smart playlists in this job, so neither panel
    await expect(page.locator('[data-testid="migration-job"] section:has(> [data-part-body]) > h3')).toHaveText(["Report", "Follow-up automation", "Imported monitoring", "Roll back"]);
    await next.getByRole("link", { name: "Review the follow-up" }).click();
    await expect(page).toHaveURL(/#part-follow-up-automation$/);
    await expect(page.getByRole("heading", { name: "Follow-up automation", level: 3 })).toBeInViewport();
  });

  test("replays held-back events only to the chosen workflows and starts imported monitoring", async ({ page }) => {
    await page.goto(`/migration/jobs/${JOB}`);
    const followup = page.getByTestId("migration-followup");
    await expect(followup.getByText("7 events held for review.")).toBeVisible();
    await expect(page.getByTestId("migration-followup-gate")).toBeVisible();
    await expect(followup.getByText("Downloads music")).toBeVisible();
    await noSeriousViolations(page, '[data-testid="migration-followup"]');

    await followup.getByRole("checkbox", { name: "Followed to download" }).uncheck();
    await followup.getByRole("checkbox", { name: "Discard the events no chosen workflow receives" }).check();
    const replay = page.waitForRequest((r) => r.url().endsWith(`/api/v1/migration/jobs/${JOB}/followup`) && r.method() === "POST");
    await page.getByTestId("migration-followup-run").click();
    expect((await replay).postDataJSON()).toEqual({ selection: { workflow_ids: [W1], discard: true } });

    const monitoring = page.getByTestId("migration-monitoring");
    await expect(page.getByTestId("migration-monitoring-items")).toHaveText(
      "Waiting paused: 3 monitored artists, 1 playlist subscription. Nothing is checked or downloaded until you start it.",
    );
    await expect(page.getByTestId("migration-monitoring-requests")).toContainText("spread over 3 days 12 hours");
    await noSeriousViolations(page, '[data-testid="migration-monitoring"]');
    await monitoring.getByRole("checkbox", { name: "1 playlist subscription" }).uncheck();
    const start = page.waitForRequest((r) => r.url().endsWith(`/api/v1/migration/jobs/${JOB}/monitoring`) && r.method() === "POST");
    await page.getByTestId("migration-monitoring-start").click();
    expect((await start).postDataJSON()).toEqual({ kinds: ["artists"] });

    const analysis = page.waitForRequest((r) => r.url().endsWith(`/api/v1/migration/jobs/${JOB}/quality-analysis`) && r.method() === "POST");
    await page.getByTestId("migration-quality-analysis-run").click();
    await analysis;
    await expect(page.getByText("Asked Sonara Quality to analyze 4 files of the 4 imported files.")).toBeVisible();
  });

  test("works at phone width", async ({ page }) => {
    await page.setViewportSize({ width: 360, height: 760 });
    await page.goto(`/migration/jobs/${JOB}`);
    await expect(page.getByTestId("migration-followup")).toBeVisible();
    await expect(page.getByTestId("migration-monitoring")).toBeVisible();
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    expect(overflow).toBeLessThanOrEqual(1);
    const box = await page.getByTestId("migration-followup-run").boundingBox();
    expect(box && box.height).toBeGreaterThanOrEqual(24);
    await noSeriousViolations(page, '[data-testid="migration-followup"]');
  });
});
