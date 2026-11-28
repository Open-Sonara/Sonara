import { expect, test, type Page } from "@playwright/test";
import { findAlbum, login, unique } from "./helpers";

/**
 * Phase 11: the recognition dashboard, the track menu's "Recognize", duplicate tiers and their settings.
 * Assertions follow what the stack really reports (fpcalc and an AcoustID key are usually missing on a test stack).
 */

interface Summary {
  enabled: boolean;
  unidentified: number;
  jobs: Record<string, number>;
  needs_review: number;
  potential_duplicates: number;
  fingerprints: { total: number; identified: number; orphaned: number };
  fpcalc_available: boolean;
  acoustid_configured: boolean;
  problem: string | null;
}

async function csrf(page: Page): Promise<string> {
  return (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "";
}

async function get<T>(page: Page, path: string): Promise<T> {
  const response = await page.request.get(`/api/v1${path}`);
  expect(response.ok(), `GET ${path}`).toBeTruthy();
  return (await response.json()) as T;
}

test.describe("recognition and duplicates", () => {
  test.beforeEach(async ({ page }) => {
    await login(page);
  });

  test("the recognition page shows the server's real summary, honest notices and queues unidentified tracks", async ({ page }) => {
    const summary = await get<Summary>(page, "/recognition/summary");

    await page.goto("/library");
    await page.getByRole("link", { name: "Recognition" }).click();
    await expect(page).toHaveURL(/\/library\/recognition$/);
    await expect(page.getByRole("heading", { level: 1, name: "Recognition" })).toBeVisible();

    const tiles = page.getByTestId("recognition-summary");
    await expect(tiles.getByTestId("recognition-unidentified-value")).toHaveText(summary.unidentified.toLocaleString("en-US"));
    await expect(tiles.getByTestId("recognition-needs-review-value")).toHaveText(summary.needs_review.toLocaleString("en-US"));
    await expect(tiles.getByTestId("recognition-identified-value")).toHaveText((summary.jobs.applied ?? 0).toLocaleString("en-US"));
    await expect(tiles.getByTestId("recognition-fingerprints-value")).toHaveText(summary.fingerprints.total.toLocaleString("en-US"));
    await expect(tiles.getByTestId("recognition-duplicates").getByRole("link", { name: "Review duplicates" })).toHaveAttribute("href", "/library/duplicates");

    // Notices say exactly what the server can and can't do.
    await expect(page.getByTestId("recognition-notice-fpcalc")).toHaveCount(summary.fpcalc_available ? 0 : 1);
    if (!summary.fpcalc_available) await expect(page.getByTestId("recognition-notice-fpcalc")).toContainText("fpcalc");
    await expect(page.getByTestId("recognition-notice-problem")).toHaveCount(summary.problem ? 1 : 0);
    if (summary.problem) await expect(page.getByTestId("recognition-notice-problem")).toContainText(summary.problem);
    const acoustidNotice = page.getByTestId("recognition-notice-acoustid");
    if (!summary.acoustid_configured) {
      await expect(acoustidNotice).toContainText("SONARA_ACOUSTID_API_KEY");
      await expect(acoustidNotice).toContainText("never required");
    } else {
      await expect(acoustidNotice).toHaveCount(0);
    }
    await expect(page.getByTestId("recognition-notice-disabled")).toHaveCount(summary.enabled ? 0 : 1);

    // Tabs carry the summary's counts; "Needs review" is the default.
    const tabs = page.getByTestId("recognition-tabs");
    await expect(tabs.getByRole("tab", { selected: true })).toHaveText(`Needs review (${summary.needs_review.toLocaleString("en-US")})`);
    if (summary.needs_review === 0) await expect(page.getByText("Needs review: nothing here")).toBeVisible();
    else await expect(page.getByTestId("recognition-job").first()).toBeVisible();
    await tabs.getByRole("tab", { name: /^Failed/ }).click();
    await expect(page).toHaveURL(/\?tab=failed$/);
    await expect(tabs.getByRole("tab", { selected: true })).toHaveText(`Failed (${(summary.jobs.failed ?? 0).toLocaleString("en-US")})`);

    // "Recognize all unidentified" queues them (202) and reports what happened.
    const queued = page.waitForResponse((r) => r.url().endsWith("/api/v1/recognition/queue") && r.request().method() === "POST");
    await page.getByTestId("recognition-queue").click();
    const response = await queued;
    expect(response.status()).toBe(202);
    const { queued: count } = (await response.json()) as { queued: number };
    await expect(page.getByText(count === 0 ? /^Nothing to recognize/ : new RegExp(`^Queued ${count.toLocaleString("en-US")} track`))).toBeVisible();
  });

  test("a job can be removed, and rows left out of a bulk approval are pointed out", async ({ page }) => {
    // The stack can't fingerprint, so the job list and the decisions are answered here.
    const track = (await get<{ items: { id: string; title: string }[] }>(page, "/tracks?limit=1&sort=title")).items[0];
    const full = await get<Record<string, unknown>>(page, `/tracks/${track.id}`);
    const now = new Date().toISOString();
    const job = {
      id: "00000000-0000-4000-8000-0000000000aa",
      status: "review",
      reason: "generic_title",
      best_score: 0.7,
      candidates: [{ key: "a", provider: "local", providers: ["local"], score: 0.7, method: "fingerprint", recording_id: null, track_id: null, title: "Night Drive", artist: "E2E", album: null, duration_s: 200 }],
      providers: ["local"],
      error: null,
      attempts: 1,
      next_attempt_at: null,
      decided_at: null,
      created_at: now,
      updated_at: now,
      track: full,
    };
    let removed = false;
    await page.route(/\/api\/v1\/recognition\?/, (route) => route.fulfill({ json: { total: removed ? 0 : 1, items: removed ? [] : [job] } }));
    await page.route(/\/api\/v1\/recognition\/approve$/, (route) => route.fulfill({ json: { applied: 0, skipped: 1, skipped_ids: [job.id] } }));
    await page.route(/\/api\/v1\/recognition\/00000000-0000-4000-8000-0000000000aa$/, (route) => {
      expect(route.request().method()).toBe("DELETE");
      removed = true;
      return route.fulfill({ status: 204, body: "" });
    });
    await page.goto("/library/recognition");
    const row = page.getByTestId("recognition-job");
    await expect(row).toContainText(track.title);
    await page.getByRole("checkbox", { name: `Select ${track.title}` }).check();
    await page.getByTestId("recognition-approve").click();
    await expect(page.getByText(`Not approved: “${track.title}”.`)).toBeVisible();
    await expect(row.getByTestId("recognition-skipped")).toBeVisible();
    await row.getByRole("button", { name: `Remove ${track.title} from this list` }).click();
    await expect(page.getByText(/Removed “.*” from the list/)).toBeVisible();
    await expect(page.getByText("Needs review: nothing here")).toBeVisible();
  });

  test("a track's menu offers Recognize, with a way to the recognition page", async ({ page }) => {
    const album = await findAlbum(page.request, 1);
    test.skip(!album, "Needs an album. Set E2E_LIBRARY_PATH when running the setup project.");
    // The request itself is answered here, so the test leaves no recognition job behind on the shared stack.
    let body: unknown = null;
    await page.route("**/api/v1/recognition/queue", async (route) => {
      body = route.request().postDataJSON();
      await route.fulfill({ status: 202, contentType: "application/json", body: JSON.stringify({ queued: 1 }) });
    });
    await page.goto(`/albums/${album!.id}`);
    const row = page.getByTestId("track-row").first();
    const title = ((await row.getAttribute("aria-label")) ?? "").split(" by ")[0];
    await row.getByRole("button", { name: `More actions for ${title}` }).click();
    await page.getByRole("menuitem", { name: "Recognize" }).click();
    const toast = page.locator("[data-sonner-toast]").filter({ hasText: "queued for recognition" });
    await expect(toast).toContainText(title);
    expect((body as { track_ids: string[] }).track_ids).toHaveLength(1);
    await toast.getByRole("button", { name: "Open" }).click();
    await expect(page).toHaveURL(/\/library\/recognition$/);
  });

  test("duplicates come in tiers with counts; related versions are explained and only dismissed", async ({ page }) => {
    const open = await get<{ total: number; tiers: Record<string, number> }>(page, "/library/duplicates?status=open&limit=1");
    await page.goto("/library/duplicates");
    const tiers = page.getByTestId("duplicate-tiers");
    const sum = [1, 2, 3].reduce((n, t) => n + (open.tiers[String(t)] ?? 0), 0);
    await expect(tiers.getByRole("tab", { selected: true })).toHaveText(`All duplicates (${sum.toLocaleString("en-US")})`);
    for (const [tier, label] of [
      [1, "Exact copies"],
      [2, "Identical recordings"],
      [3, "Probable duplicates"],
      [4, "Related versions"],
    ] as const) {
      await expect(page.getByTestId(`duplicate-tier-${tier}`)).toHaveText(`${label} (${(open.tiers[String(tier)] ?? 0).toLocaleString("en-US")})`);
    }
    await page.getByTestId("duplicate-tier-4").click();
    await expect(page).toHaveURL(/\?tier=4$/);
    await expect(page.getByTestId("duplicate-tier-help")).toContainText("only be dismissed");
    if ((open.tiers["4"] ?? 0) > 0) {
      const group = page.getByTestId("duplicate-group").first();
      await expect(group.getByRole("button", { name: "Dismiss" })).toBeVisible();
      await expect(group.getByRole("button", { name: /Merge/ })).toHaveCount(0);
    } else {
      await expect(page.getByText(/No related versions found|Related versions are turned off/)).toBeVisible();
    }
    // The status tabs keep the tier.
    await page.getByRole("tab", { name: "Resolved" }).click();
    await expect(page).toHaveURL(/\?tab=resolved&tier=4$/);
  });

  test("recognition and duplicate settings save through their groups and are put back", async ({ page }) => {
    const headers = { "X-CSRF-Token": await csrf(page) };
    const recognition = await get<Record<string, unknown> & { auto_apply_score: number }>(page, "/settings/recognition");
    const duplicates = await get<Record<string, unknown> & { min_confidence: number }>(page, "/settings/duplicates");
    try {
      await page.goto("/settings/recognition");
      await expect(page.getByTestId("recognition-settings")).toBeVisible();
      await expect(page.getByTestId("fingerprint-database")).toBeVisible();
      const score = page.getByLabel("Apply automatically from");
      await score.fill("85");
      await page.getByRole("button", { name: "Save changes" }).click();
      await expect(page.getByText("Recognition settings saved")).toBeVisible();
      expect((await get<{ auto_apply_score: number }>(page, "/settings/recognition")).auto_apply_score).toBe(0.85);
      await score.fill("40");
      await page.getByRole("button", { name: "Save changes" }).click();
      await expect(page.getByText("Use 50–100%.")).toBeVisible();

      await page.goto("/settings/duplicates");
      await expect(page.getByTestId("duplicate-settings")).toContainText("Files are never deleted");
      await page.getByRole("combobox", { name: "When duplicates are found" }).click();
      await page.getByRole("option", { name: "Keep the best quality" }).click();
      await expect(page.getByTestId("duplicate-settings")).toContainText("Merge into the best-quality track");
      await page.getByLabel("Minimum confidence").fill("95");
      await page.getByRole("button", { name: "Save changes" }).click();
      await expect(page.getByText("Duplicate settings saved")).toBeVisible();
      const saved = await get<{ action: string; min_confidence: number }>(page, "/settings/duplicates");
      expect(saved).toMatchObject({ action: "keep_best", min_confidence: 0.95 });
    } finally {
      expect((await page.request.put("/api/v1/settings/recognition", { data: recognition, headers })).ok()).toBeTruthy();
      expect((await page.request.put("/api/v1/settings/duplicates", { data: duplicates, headers })).ok()).toBeTruthy();
    }
  });

  test("people without metadata.edit don't see recognition", async ({ page, browser, baseURL }) => {
    const headers = { "X-CSRF-Token": await csrf(page) };
    const roles = (await get<{ items: { code: string; permissions: string[] }[] }>(page, "/roles")).items;
    const role = roles.find((r) => r.code === "user" && !r.permissions.includes("metadata.edit")) ?? roles.find((r) => !r.permissions.includes("metadata.edit"));
    test.skip(!role, "Needs a role without metadata.edit.");
    const username = unique("recog");
    const password = "e2e recognition passphrase";
    const created = await page.request.post("/api/v1/users", { data: { username, password, display_name: "E2E Listener", roles: [role!.code] }, headers });
    expect(created.ok()).toBeTruthy();
    const user = (await created.json()) as { id: string };
    const other = await browser.newContext({ baseURL });
    const p = await other.newPage();
    try {
      await login(p, username, password);
      await p.goto("/library");
      await expect(p.getByRole("heading", { level: 1, name: "Your Library" })).toBeVisible();
      await expect(p.getByRole("link", { name: "Recognition" })).toHaveCount(0);
      await p.goto("/library/recognition");
      await expect(p.getByText("You don’t have access to this page")).toBeVisible();
      expect((await p.request.get("/api/v1/recognition/summary")).status()).toBe(403);
    } finally {
      await other.close();
      expect((await page.request.delete(`/api/v1/users/${user.id}`, { headers })).status()).toBe(204);
    }
  });
});
