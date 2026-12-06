import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page, type Route } from "@playwright/test";
import { login } from "./helpers";

/**
 * Phase 38 (Sonara Migration): the register page for a claim invitation (whose account it is), the Synchronization page
 * (a disconnected source reads as disconnected, with a way to connect it again; Synchronize now opens the job it
 * starts) and the Reports page (administrators pick from everyone's migrations, each saying whose it is). The stack
 * has no claim invitation, sources or finished migrations to show, so their endpoints are mocked with page.route;
 * nothing is written.
 */

const TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"];
const AT = "2026-12-06T09:00:00Z";
const PLAN_HOME = "0193a2b4-0000-7000-8000-00000000e3a1";
const PLAN_PLEX = "0193a2b4-0000-7000-8000-00000000e3a2";
const HOME = "0193a2b4-0000-7000-8000-00000000e3b1";
const PLEX = "0193a2b4-0000-7000-8000-00000000e3b2";
const SYNC_JOB = "0193a2b4-0000-7000-8000-00000000e3c1";
const OTHER_JOB = "0193a2b4-0000-7000-8000-00000000e3c2";
const ORPHAN_JOB = "0193a2b4-0000-7000-8000-00000000e3c3";
const SAM = "0193a2b4-0000-7000-8000-00000000e3d1";

async function noSeriousViolations(page: Page, include: string) {
  await page.waitForTimeout(300);
  const result = await new AxeBuilder({ page }).withTags(TAGS).include(include).analyze();
  const blocking = result.violations.filter((v) => v.impact === "serious" || v.impact === "critical");
  expect(blocking.map((v) => `${v.id}: ${v.help}`)).toEqual([]);
}

function plan(id: string, name: string, sourceId: string, ownerId: string | null = null) {
  return {
    id,
    owner_id: ownerId,
    source_id: sourceId,
    name,
    mode: "simple",
    wizard_step: "finish",
    categories: { playlists: { enabled: true, options: {} } },
    media_mode: null,
    matching: {},
    metadata_policy: {},
    playlist_conflict: "separate",
    automation_policy: { mode: "suppress" },
    sync: {},
    state: "ready",
    template_ref: null,
    cutover_at: null,
    created_at: AT,
    updated_at: AT,
    user_mappings: [],
  };
}

function source(id: string, name: string, adapter: string, overrides: Record<string, unknown> = {}) {
  return {
    id,
    adapter,
    name,
    owner_id: null,
    scope: "personal",
    base_url: "https://music.example.org",
    account_ref: "alice",
    installation_id: null,
    detected_version: null,
    provider_account_id: null,
    storage_location_id: null,
    library_root_id: null,
    upload_ids: [],
    settings: {},
    capabilities: null,
    capabilities_checked_at: null,
    state: "active",
    last_error: null,
    last_tested_at: AT,
    created_at: AT,
    updated_at: AT,
    disconnected_at: null,
    credential: { kind: "password", key_hint: null, remove_after: "never", expires_at: null, has_ca: false, has_extra: false, created_at: AT, updated_at: AT, last_used_at: null },
    ...overrides,
  };
}

function job(id: string, overrides: Record<string, unknown> = {}) {
  return {
    id,
    kind: "import",
    state: "completed",
    step: null,
    waiting_for: null,
    plan_id: PLAN_HOME,
    source_id: HOME,
    owner_id: null,
    counters: {},
    preview_at: AT,
    preview_expires_at: null,
    approved_at: AT,
    approved_by_id: null,
    started_at: AT,
    finished_at: "2026-12-06T09:20:00Z",
    created_at: AT,
    error: null,
    automation_policy: {},
    open_reviews: 0,
    rollback_of_id: null,
    followup_reviewed_at: null,
    stages: [],
    ...overrides,
  };
}

/** Two finished configurations: one from a connected server, one from a source that was disconnected. */
async function mockPlans(page: Page) {
  await page.route("**/api/v1/migration/plans?*", (route) => route.fulfill({ json: { items: [plan(PLAN_HOME, "From the home server", HOME), plan(PLAN_PLEX, "From the old Plex", PLEX)] } }));
  await page.route("**/api/v1/migration/sources?*", (route) =>
    route.fulfill({
      json: { items: [source(HOME, "Home server", "navidrome"), source(PLEX, "Old Plex", "plex", { state: "disconnected", disconnected_at: AT, credential: null })] },
    }),
  );
  await page.route("**/api/v1/migration/plans/*/cutover", (route) => route.fulfill({ json: { items: [] } }));
}

test.describe("Sonara Migration: claiming an account, synchronization and reports", () => {
  test("a claim invitation says whose account it is", async ({ page }) => {
    await page.route("**/api/v1/auth/invites/*", (route) =>
      route.fulfill({ json: { valid: true, role: "user", email: null, expires_at: "2026-12-20T10:00:00Z", claim: { username: "bob", display_name: "Bob", imported: true } } }),
    );
    // signed out: the link is opened by the person the account was made for
    await page.goto("/register?invite=e2e-claim-invitation");
    await expect(page.getByRole("heading", { name: "Claim your Sonara account" })).toBeVisible();
    await expect(page.getByTestId("claim-notice")).toContainText("You’re claiming the account “Bob” that an administrator set up with your imported music.");
    const form = page.getByRole("form", { name: "Claim account" });
    await expect(form.getByLabel("Username")).toHaveValue("bob");
    await expect(form.getByRole("button", { name: "Claim account" })).toBeVisible();
    await noSeriousViolations(page, 'form[aria-label="Claim account"]');
  });

  test.describe("signed in", () => {
    test.beforeEach(async ({ page }) => {
      await login(page);
    });

    test("a disconnected source reads as disconnected, and Synchronize now opens the job it starts", async ({ page }) => {
      await mockPlans(page);
      const started = job(SYNC_JOB, { kind: "sync", state: "queued", step: "validate", preview_at: null, approved_at: null, finished_at: null });
      await page.route(`**/api/v1/migration/plans/${PLAN_HOME}/sync`, (route: Route) => route.fulfill({ status: 202, json: started }));
      await page.route(`**/api/v1/migration/jobs/${SYNC_JOB}`, (route: Route) => route.fulfill({ json: started }));
      await page.goto("/migration/sync");

      const plex = page.getByTestId("sync-plan").filter({ hasText: "From the old Plex" });
      const plexSource = plex.getByTestId("sync-source");
      await expect(plexSource).toContainText("From Old Plex");
      await expect(plexSource.getByText("Disconnected", { exact: true })).toBeVisible();
      await expect(plexSource.getByRole("link", { name: "Connect it again" })).toHaveAttribute("href", `/migration/sources/${PLEX}`);
      await expect(plex).not.toContainText("source was removed");
      await expect(plex.getByRole("button", { name: "Synchronize now" })).toHaveCount(0);
      await noSeriousViolations(page, '[data-testid="sync-source"]');

      const home = page.getByTestId("sync-plan").filter({ hasText: "From the home server" });
      await expect(home.getByTestId("sync-source").getByRole("link")).toHaveCount(0);
      await home.getByRole("button", { name: "Synchronize now" }).click();
      await expect(page).toHaveURL(new RegExp(`/migration/jobs/${SYNC_JOB}$`));
      await expect(page.getByText(/^Making the preview: Sonara is reading the source/)).toBeVisible();
    });

    test("administrators pick from everyone's migrations, each saying whose it is", async ({ page }) => {
      await mockPlans(page);
      const asked: string[] = [];
      await page.route("**/api/v1/migration/jobs?*", (route) => {
        asked.push(new URL(route.request().url()).searchParams.get("everyone") ?? "");
        return route.fulfill({ json: { items: [job(OTHER_JOB, { owner_id: SAM }), job(ORPHAN_JOB, { plan_id: PLAN_PLEX, source_id: PLEX })], next_cursor: null } });
      });
      await page.route("**/api/v1/users?*", (route) => route.fulfill({ json: { items: [{ id: SAM, username: "sam", display_name: "Sam" }], next_cursor: null } }));
      await page.goto("/migration/reports");

      await page.getByRole("combobox", { name: "Migration" }).click();
      await expect(page.getByRole("option", { name: /^From the home server, .+ \(Completed\), by Sam$/ })).toBeVisible();
      await expect(page.getByRole("option", { name: /^From the old Plex, .+ \(Completed\), by an account that was removed$/ })).toBeVisible();
      expect(asked).toContain("true"); // everyone's
    });
  });
});
