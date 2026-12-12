import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";
import { deleteUserAccount, findAlbum, login, unique } from "./helpers";

/**
 * Phase 34: transfer allowances on the real stack. A listener whose daily allowance (music on this server counts) is
 * used up gets a clear message instead of a retry loop; the allowance and usage protection pages pass axe. The
 * allowance covers only a user made for this test, so other specs keep streaming.
 */

const csrfOf = async (cookies: { name: string; value: string }[]) => cookies.find((c) => c.name === "sonara_csrf")?.value ?? "";

test.describe("allowances", () => {
  test("a used-up allowance stops playback with a message that says why", async ({ page, browser, baseURL }) => {
    await login(page);
    const headers = { "X-CSRF-Token": await csrfOf(await page.context().cookies()) };
    const username = unique("e2e-allowance");
    const password = "e2e allowance password 1";
    const created = await page.request.post("/api/v1/users", { data: { username, password, display_name: "E2E Allowance", roles: ["user"] }, headers });
    expect(created.ok()).toBeTruthy();
    const userId = ((await created.json()) as { id: string }).id;
    const made = await page.request.post("/api/v1/storage/allowances", {
      data: { name: `E2E daily ${username}`, scope: "user", scope_id: userId, deliveries: "all", period: "day", transfer_bytes: 1, actions: [] },
      headers,
    });
    expect(made.status()).toBe(201);
    const allowanceId = ((await made.json()) as { id: string }).id;
    const other = await browser.newContext({ baseURL });
    try {
      const listener = await other.newPage();
      await login(listener, username, password);
      const album = await findAlbum(listener.request, 1);
      test.skip(!album, "Needs an album.");
      const tracks = ((await (await listener.request.get(`/api/v1/albums/${album!.id}`)).json()) as { tracks: { id: string }[] }).tracks;
      // The first byte uses the allowance up; the next stream is refused with what to do.
      // (the response is cut after that byte: the connection may close early)
      await listener.request.get(`/api/v1/tracks/${tracks[0].id}/stream`).catch(() => undefined);
      const refused = await listener.request.get(`/api/v1/tracks/${tracks[0].id}/stream`);
      expect(refused.status()).toBe(403);
      const error = ((await refused.json()) as { error: { code: string; message: string; details: Record<string, unknown> } }).error;
      expect(error.code).toBe("quota_exhausted");
      expect(error.message).toContain("is used up for today");
      expect(error.details.what_to_do).toBeTruthy();

      // In the player: the audio request waits a moment so the stream details arrive first (the player learns the
      // server enforces limits), then the refusal is explained and never retried in a loop.
      let streams = 0;
      await listener.route(/\/api\/v1\/tracks\/[^/]+\/stream(\?|$)/, async (route) => {
        streams += 1;
        await new Promise((resolve) => setTimeout(resolve, 1200));
        await route.continue();
      });
      await listener.goto(`/albums/${album!.id}`);
      await listener.getByTestId("collection-play").click();
      await expect(listener.getByText(/Streaming allowance used up/).first()).toBeVisible({ timeout: 20_000 });
      await expect(listener.getByText(/It resets on \d{4}-\d{2}-\d{2}/).first()).toBeVisible();
      await listener.waitForTimeout(3000);
      expect(streams).toBeLessThanOrEqual(tracks.length + 1); // each track tried once at most, no retries
    } finally {
      await other.close();
      await page.request.delete(`/api/v1/storage/allowances/${allowanceId}`, { headers });
      await deleteUserAccount(page.request, userId, headers);
    }
  });

  test("the allowance editor and the usage protection page", async ({ page }) => {
    await login(page);
    const headers = { "X-CSRF-Token": await csrfOf(await page.context().cookies()) };
    const name = unique("E2E allowance");
    await page.goto("/settings/storage/allowances");
    await expect(page.getByRole("heading", { name: "Allowances", exact: true })).toBeVisible();
    await page.getByRole("button", { name: "New allowance" }).click();
    const dialog = page.getByRole("dialog");
    await dialog.getByLabel("Name").fill(name);
    await dialog.getByLabel(/^Streams at once/).fill("3");
    await dialog.getByRole("button", { name: "Move “Turn off prefetching” up" }).click();
    expect(await new AxeBuilder({ page }).include("[role=dialog]").analyze().then((r) => r.violations)).toEqual([]);
    const saved = page.waitForResponse((r) => r.url().endsWith("/api/v1/storage/allowances") && r.request().method() === "POST");
    await dialog.getByRole("button", { name: "Add allowance" }).click();
    const allowance = (await (await saved).json()) as { id: string; actions: string[]; enabled: boolean };
    try {
      expect(allowance.actions).toEqual(["disable_prefetch", "prefer_local"]);
      const card = page.getByTestId("allowance").filter({ hasText: name });
      await expect(card).toContainText("3 streams at once");
      await expect(card).toContainText("When it runs out: Turn off prefetching → Play a copy on this server → Refuse the stream");
      // Off again before anything else streams with it.
      await card.getByRole("switch", { name: `${name} on` }).click();
      await expect(card).toContainText("Off");
      expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);

      await page.goto("/settings/storage/protection");
      await expect(page.getByRole("heading", { name: "Usage protection" })).toBeVisible();
      await expect(page.getByTestId("protection-status")).toBeVisible();
      await expect(page.getByRole("heading", { name: "Limits and detection" })).toBeVisible();
      expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
    } finally {
      await page.request.delete(`/api/v1/storage/allowances/${allowance.id}`, { headers });
    }
  });

  test("the player says why when the server refuses a stream (answered here)", async ({ page }) => {
    await login(page);
    const album = await findAlbum(page.request, 1);
    test.skip(!album, "Needs an album.");
    await page.route(/\/api\/v1\/tracks\/[^/]+\/stream-info/, (route) =>
      route.fulfill({
        status: 429,
        contentType: "application/json",
        body: JSON.stringify({ error: { code: "stream_limit", message: "You’re already streaming on 2 devices, the most allowed. Stop playback on another device and try again.", details: { reason: "stream_limit", limit: 2, active: 2 }, request_id: null } }),
      }),
    );
    await page.route(/\/api\/v1\/tracks\/[^/]+\/stream(\?|$)/, async (route) => {
      await new Promise((resolve) => setTimeout(resolve, 1200));
      await route.fulfill({ status: 429, contentType: "application/json", body: "{}" });
    });
    await page.goto(`/albums/${album!.id}`);
    await page.getByTestId("collection-play").click();
    await expect(page.getByText(/Too many devices streaming/).first()).toBeVisible({ timeout: 20_000 });
    await expect(page.getByText(/Stop playback on another device and try again\. Playback stopped\./).first()).toBeVisible();
  });
});
