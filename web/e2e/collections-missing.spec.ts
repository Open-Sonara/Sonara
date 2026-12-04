import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page, type Route } from "@playwright/test";
import { login, unique } from "./helpers";

/**
 * Phase 35 (Sonara Collections), acquisition: the missing recordings manager and a completion preview. The stack has
 * no catalog or acquisition sources to fill a collection with missing recordings, so those lists, actions and the
 * preview job are mocked with page.route; the collection itself, the pages, navigation and dialogs are real. Each test
 * deletes the collection it made; nothing depends on other specs.
 */

const TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"];
const MISSING = "/api/v1/library/missing-recordings";

async function csrf(page: Page): Promise<string> {
  return (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "";
}

async function noSeriousViolations(page: Page, include: string) {
  await page.waitForTimeout(300);
  const result = await new AxeBuilder({ page }).withTags(TAGS).include(include).analyze();
  const blocking = result.violations.filter((v) => v.impact === "serious" || v.impact === "critical");
  expect(blocking.map((v) => `${v.id}: ${v.help}`)).toEqual([]);
}

async function makeCollection(page: Page, name: string): Promise<{ id: string; name: string }> {
  const created = await page.request.post("/api/v1/collections", { data: { kind: "recording_set", name }, headers: { "X-CSRF-Token": await csrf(page) } });
  expect(created.status()).toBe(201);
  return (await created.json()) as { id: string; name: string };
}

async function removeCollection(page: Page, id: string | null) {
  if (id) await page.request.delete(`/api/v1/collections/${id}`, { headers: { "X-CSRF-Token": await csrf(page) } });
}

function recording(n: number, collection: { id: string; name: string }, over: Record<string, unknown> = {}) {
  return {
    id: `0193a2b4-0000-7000-8000-00000000000${n}`,
    identity_key: `isrc:USRC1760783${n}`,
    title: `Mock Missing ${n}`,
    artist_name: "Desert Lights",
    release_title: "Dunes",
    length_ms: 200_000,
    isrc: `USRC1760783${n}`,
    musicbrainz_recording_id: null,
    required_version: null,
    quality_constraint: {},
    status: "missing",
    priority: 40 - n,
    priority_score: 40 - n,
    priority_override: null,
    candidate_confidence: null,
    candidates: 0,
    authorized_candidates: 0,
    discovered_at: "2026-12-01T10:00:00Z",
    discovery_source: "catalog",
    last_searched_at: null,
    search_count: 0,
    next_retry_at: null,
    deferred_reason: null,
    failure: null,
    decision: null,
    decided_at: null,
    download_job: null,
    resolved_track_id: null,
    resolved_at: null,
    collections: [{ id: collection.id, name: collection.name }],
    collections_count: 1,
    ...over,
  };
}

async function mockMissing(page: Page, items: Record<string, unknown>[], acted: string[]) {
  const counts = { missing: 2, review: 1, awaiting_approval: 0, queued: 0, acquiring: 0, processing: 0, verifying: 0, completed: 0, open: 3, total: 3, deferred: 1 };
  await page.route(
    (url) => url.pathname.startsWith(MISSING),
    async (route: Route) => {
      const url = new URL(route.request().url());
      const method = route.request().method();
      if (url.pathname === MISSING) return route.fulfill({ json: { items, next_cursor: null } });
      if (url.pathname === `${MISSING}/counts`) return route.fulfill({ json: counts });
      if (url.pathname === `${MISSING}/actions` && method === "POST") {
        const body = route.request().postDataJSON() as { ids: string[]; action: string };
        acted.push(`bulk:${body.action}:${body.ids.length}`);
        return route.fulfill({ json: { items: body.ids.map((id) => ({ id, ok: true, status: "ignored", message: null })) } });
      }
      const parts = url.pathname.slice(MISSING.length + 1).split("/");
      if (parts.length === 2 && method === "POST") {
        acted.push(`${parts[1]}:${parts[0]}`);
        return route.fulfill({ json: { id: parts[0], status: "queued", message: "Requested.", outcome: "requested", job_id: "j1" } });
      }
      // `/history` is the real one (the phone test checks the stack's own history)
      if (parts.length === 1 && parts[0] !== "history" && method === "GET") {
        const found = items.find((i) => i.id === parts[0]) ?? items[0];
        return route.fulfill({
          json: {
            ...found,
            source_candidates: [{ url: "https://www.youtube.com/watch?v=mockVid0001", provider: "youtube", provider_name: "YouTube", title: "Mock Missing 1", artist: "Desert Lights", channel: "Desert Lights", duration_s: 200, score: 97, authorized: true, note: null, fits: true, rejected: false }],
            matches: [],
            wishlist: [],
            missing_originals: [],
            decided_by: null,
            priority_factors: [{ factor: "favorite_artist", points: 30 }, { factor: "age", points: 3 }],
            policies: [{ collection_id: (found.collections as { id: string }[])[0].id, name: "Mock", mode: "ask", source: "collection" }],
            can: { acquire: true, approve: true, decide: true },
          },
        });
      }
      return route.continue();
    },
  );
}

test.describe("Sonara Collections: missing recordings", () => {
  test.beforeEach(async ({ page }) => {
    await login(page);
  });

  test("the manager lists, explains, requests and acts on a selection", async ({ page }) => {
    const collection = await makeCollection(page, unique("E2E missing"));
    const acted: string[] = [];
    try {
      await mockMissing(page, [recording(1, collection), recording(2, collection, { status: "review", failure: { kind: "verification", message: "It's another version (nightcore), not the original recording." } }), recording(3, collection, { deferred_reason: "daily_acquisitions", next_retry_at: "2026-12-05T10:00:00Z" })], acted);
      await page.goto("/collections");
      await page.getByRole("navigation", { name: "Collections" }).getByRole("link", { name: "Missing recordings" }).click();
      await expect(page).toHaveURL(/\/collections\/missing$/);
      await expect(page.getByRole("navigation", { name: "Collections" }).getByRole("link", { name: "Missing recordings" })).toHaveAttribute("aria-current", "page");
      const rows = page.getByTestId("missing-recording");
      await expect(rows).toHaveCount(3);
      await expect(page.getByTestId("missing-counts")).toContainText("3 still missing");
      await expect(rows.nth(1)).toContainText("Needs review");
      await expect(rows.nth(1).getByTestId("missing-note")).toContainText("nightcore");
      await expect(rows.nth(2).getByTestId("missing-note")).toContainText("Waiting for today’s limit of automatic acquisitions");
      await noSeriousViolations(page, '[data-testid="missing-recordings"]');

      // details: sources, why the priority, which mode applies
      await rows.first().getByRole("button", { name: "Details" }).click();
      const details = rows.first().getByTestId("missing-details");
      await expect(details).toContainText("Your favorite artist: +30");
      await expect(details).toContainText("Request approval");
      await expect(details.getByRole("list", { name: "Sources found" })).toContainText("Authorized");

      // one request, then a bulk action
      await rows.first().getByRole("button", { name: "Request" }).click();
      await expect.poll(() => acted).toContain(`acquire:${recording(1, collection).id}`);
      await page.getByLabel("Select all shown").check();
      await page.getByTestId("missing-bulk").getByRole("button", { name: "Ignore" }).click();
      await expect.poll(() => acted).toContain("bulk:ignore:3");
    } finally {
      await removeCollection(page, collection.id);
    }
  });

  test("a completion preview shows estimates and is confirmed", async ({ page }) => {
    const collection = await makeCollection(page, unique("E2E preview"));
    let confirmed = false;
    try {
      await page.route(`**/api/v1/collections/${collection.id}/preview`, (route) =>
        route.fulfill({ status: 202, json: { job: { id: "p1", kind: "preview", collection_id: collection.id, state: "queued", progress: null, params: {}, result: {}, error: null, expires_at: null, created_at: "2026-12-04T10:00:00Z", started_at: null, finished_at: null } } }),
      );
      await page.route("**/api/v1/collection-jobs/p1", (route) =>
        route.fulfill({
          json: {
            id: "p1",
            kind: "preview",
            collection_id: collection.id,
            state: "ready",
            progress: 1,
            params: {},
            error: null,
            expires_at: "2026-12-05T10:00:00Z",
            created_at: "2026-12-04T10:00:00Z",
            started_at: "2026-12-04T10:00:00Z",
            finished_at: null,
            result: {
              estimated: true,
              expected: { artists: 1, releases: 2, recordings: 120 },
              existing: 60,
              quality_upgrades: 0,
              missing: 58,
              excluded: 4,
              unverified: 2,
              duplicates_avoided: { total: 3, same_recording: 1, already_requested: 1, already_owned: 1 },
              to_acquire: 55,
              ignored: 0,
              storage: { estimated: true, basis: "default", bytes_per_recording: 4_800_000, local_bytes: 264_000_000, cloud_bytes: 0, acquisition_bytes: 264_000_000, replication_bytes: 0, replication_locations: [], acquisition_seconds: null, replication_seconds: null },
              cost: { estimated: true, notice: "Estimated from the prices entered for the locations and this job's size; the provider's bill can differ.", totals: [], not_priced: [] },
              quotas: [{ key: "server_day", label: "Automatic acquisitions today, server", value: 3, maximum: 25, unit: "acquisitions", applies_to: "automatic", blocks: true }],
              unavailable: { count: 0, items: [] },
              policies: { mode: "disabled", source: "collection", collection_mode: "disabled", monitoring: "disabled", profile: null, auto_acquire_enabled: false, requester_can_request: true, require_approval: true, authorized_sources_only: true, quality_known_before_download: false },
              needs_confirmation: true,
              thresholds: { confirm_over_requirements: 50, confirm_over_gb: 5 },
              missing_items: [],
              computed_at: "2026-12-04T10:00:00Z",
            },
          },
        }),
      );
      await page.route("**/api/v1/collection-jobs/p1/confirm", (route) => {
        confirmed = true;
        return route.fulfill({ status: 202, json: { job: { id: "c1", kind: "complete", collection_id: collection.id, state: "queued", progress: null, params: { preview_job_id: "p1" }, result: {}, error: null, expires_at: null, created_at: "2026-12-04T10:00:00Z", started_at: null, finished_at: null } } });
      });
      await page.goto(`/collections/${collection.id}`);
      await page.getByTestId("collection-preview").click();
      const dialog = page.getByTestId("completion-preview");
      await expect(dialog.getByTestId("preview-result")).toBeVisible();
      await expect(dialog.getByTestId("preview-to-acquire")).toHaveText(/55/);
      await expect(dialog.getByTestId("preview-local-bytes")).toContainText("264 MB");
      await expect(dialog.getByTestId("preview-notice")).toContainText("Estimates:");
      await expect(dialog.getByText("Would be reached")).toBeVisible();
      await noSeriousViolations(page, '[data-testid="completion-preview"]');
      await dialog.getByTestId("preview-confirm").click();
      await expect.poll(() => confirmed).toBe(true);
      await expect(dialog).toBeHidden();
    } finally {
      await removeCollection(page, collection.id);
    }
  });

  test("works at phone width, with the review queue and history", async ({ page }) => {
    await page.setViewportSize({ width: 360, height: 760 });
    const collection = await makeCollection(page, unique("E2E phone missing"));
    try {
      await mockMissing(page, [recording(1, collection)], []);
      await page.goto("/collections/missing");
      const row = page.getByTestId("missing-recording").first();
      await expect(row).toBeVisible();
      const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
      expect(overflow).toBeLessThanOrEqual(1);
      const box = await row.getByRole("button", { name: "Request" }).boundingBox();
      expect(box && box.height).toBeGreaterThanOrEqual(24);
      await noSeriousViolations(page, '[data-testid="missing-recordings"]');
      // the real review queue and history of this stack (whatever they hold) render and pass axe
      await page.goto("/collections/review");
      await expect(page.getByTestId("review-queue")).toBeVisible();
      await noSeriousViolations(page, '[data-testid="review-queue"]');
      await page.goto("/collections/history");
      await expect(page.getByTestId("acquisition-history")).toBeVisible();
      await noSeriousViolations(page, '[data-testid="acquisition-history"]');
      await page.goto("/collections/ignored");
      await expect(page.getByTestId("ignored-items")).toBeVisible();
    } finally {
      await removeCollection(page, collection.id);
    }
  });
});
