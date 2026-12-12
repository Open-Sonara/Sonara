import { expect, test, type APIRequestContext, type Page } from "@playwright/test";
import { login, unique, waitForLibrary } from "./helpers";

/**
 * Sonara Vault (Phase 40), W2: the recovery pages against a running stack. A recording goes to the recycle bin
 * from its page and comes back from the bin; a playlist's earlier revision is restored from its History tab; the
 * Explorer opens a recovery point made through the API in setup and prepares a restore preview. Restore tests may
 * answer `not_available` (the test database role can't create databases): either outcome is accepted.
 */

async function csrf(page: Page): Promise<Record<string, string>> {
  const token = (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "";
  return { "X-CSRF-Token": token };
}

/** Waits for a Vault job to end and returns it. */
async function settle(request: APIRequestContext, jobId: string, timeoutMs = 180_000): Promise<{ status: string; point_id: string | null; error: string | null }> {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    const job = (await (await request.get(`/api/v1/vault/jobs/${jobId}`)).json()) as { status: string; point_id: string | null; error: string | null };
    if (["completed", "failed", "cancelled"].includes(job.status)) return job;
    await new Promise((resolve) => setTimeout(resolve, 2000));
  }
  throw new Error(`Vault job ${jobId} didn't finish in time`);
}

test.describe("Sonara Vault recovery", () => {
  test.describe.configure({ mode: "serial" });

  test("moves a recording to the recycle bin from its page and restores it from the bin", async ({ page }) => {
    test.setTimeout(120_000);
    await login(page);
    const tracks = await waitForLibrary(page.request, 1);
    test.skip(tracks < 1, "Needs a track. Set E2E_LIBRARY_PATH when running the setup project.");
    const headers = await csrf(page);
    const track = ((await (await page.request.get("/api/v1/tracks?limit=1&sort=title")).json()) as { items: { id: string; title: string }[] }).items[0];
    expect(track).toBeTruthy();
    let entryId: string | null = null;
    try {
      await page.goto(`/tracks/${track!.id}`);
      await page.getByRole("button", { name: /Move to recycle bin/ }).first().click();
      const dialog = page.getByTestId("vault-trash-dialog");
      await expect(dialog).toBeVisible();
      const moved = page.waitForResponse((r) => r.url().endsWith("/vault/recycle-bin/trash") && r.request().method() === "POST");
      await dialog.getByRole("button", { name: "Move to recycle bin" }).click();
      const answer = await moved;
      expect(answer.ok()).toBeTruthy();
      entryId = ((await answer.json()) as { entries: { id: string }[] }).entries[0]?.id ?? null;

      await page.goto("/vault/recycle-bin");
      await expect(page.getByTestId("vault-recycle-bin")).toBeVisible();
      const entry = page.getByTestId("vault-bin-entry").filter({ hasText: track!.title }).first();
      await expect(entry).toBeVisible();
      const restored = page.waitForResponse((r) => /\/vault\/recycle-bin\/[^/]+\/restore$/.test(r.url()) && r.request().method() === "POST");
      await entry.getByRole("button", { name: /^Restore/ }).first().click();
      expect((await restored).ok()).toBeTruthy();
      entryId = null;
      await expect.poll(async () => (await page.request.get(`/api/v1/tracks/${track!.id}`)).status()).toBe(200);
    } finally {
      if (entryId) await page.request.post(`/api/v1/vault/recycle-bin/${entryId}/restore`, { data: {}, headers });
    }
  });

  test("restores an earlier revision of a playlist from its History tab", async ({ page }) => {
    await login(page);
    const headers = await csrf(page);
    const name = unique("E2E vault playlist");
    const made = await page.request.post("/api/v1/playlists", { data: { name }, headers });
    expect(made.ok()).toBeTruthy();
    const { id } = (await made.json()) as { id: string };
    try {
      const renamed = await page.request.patch(`/api/v1/playlists/${id}`, { data: { name: `${name} renamed` }, headers });
      expect(renamed.ok()).toBeTruthy();

      await page.goto(`/playlists/${id}`);
      await page.getByRole("tab", { name: "History" }).click();
      const history = page.getByTestId("playlist-history");
      await expect(history).toBeVisible();
      const revision = history.getByTestId("vault-revision").first();
      await expect(revision).toBeVisible();
      await revision.getByRole("button", { name: /Restore…/ }).click();
      const dialog = page.getByTestId("vault-revision-restore");
      await expect(dialog).toBeVisible();
      // "Put back missing tracks" is the default and leaves the name alone; the whole revision brings it back.
      await dialog.getByRole("radio", { name: "Make it exactly this revision" }).click();
      await dialog.getByTestId("vault-revision-restore-confirm").click();
      await expect(page.getByTestId("vault-revision-result")).toBeVisible();
      await expect.poll(async () => ((await (await page.request.get(`/api/v1/playlists/${id}`)).json()) as { name: string }).name).toBe(name);
    } finally {
      await page.request.delete(`/api/v1/playlists/${id}`, { headers });
    }
  });

  test("opens the Explorer on a recovery point and previews restoring a playlist", async ({ page }) => {
    test.setTimeout(300_000);
    await login(page);
    const headers = await csrf(page);
    const name = unique("E2E vault explorer");
    const made = await page.request.post("/api/v1/playlists", { data: { name }, headers });
    expect(made.ok()).toBeTruthy();
    const { id } = (await made.json()) as { id: string };
    try {
      // Setup: a recovery point of the database and settings, at this server's backup folder.
      const backup = await page.request.post("/api/v1/vault/backups", { data: { kind: "metadata", note: "E2E explorer" }, headers });
      expect(backup.status()).toBe(202);
      const job = await settle(page.request, ((await backup.json()) as { job: { id: string } }).job.id);
      expect(job.status, job.error ?? "").toBe("completed");
      const pointId = job.point_id ?? ((await (await page.request.get("/api/v1/vault/recovery-points?limit=1")).json()) as { items: { id: string }[] }).items[0]?.id;
      expect(pointId).toBeTruthy();

      await page.goto(`/vault/explorer?point=${pointId}`);
      await expect(page.getByTestId("vault-explorer")).toBeVisible();
      // The point's index may be read first; the page follows that and opens when it's done.
      await expect(page.getByTestId("vault-explorer-point")).toBeVisible();
      // The app's top bar and sidebar have their own "Show" and "Search": use the Explorer's.
      const explorer = page.getByTestId("vault-explorer");
      await explorer.getByRole("combobox", { name: "Show", exact: true }).click({ timeout: 120_000 });
      await page.getByRole("option", { name: /^Playlists/ }).click();
      await explorer.getByLabel("Search", { exact: true }).fill(name);
      const item = page.getByTestId("vault-explorer-item").filter({ hasText: name });
      await expect(item).toBeVisible({ timeout: 60_000 });
      await item.getByRole("checkbox").click();
      await page.getByTestId("vault-explorer-selection").getByRole("button", { name: /Preview restore/ }).click();
      const start = page.getByTestId("vault-restore-start");
      await expect(start).toBeVisible();
      await start.getByTestId("vault-restore-preview").click();
      await page.waitForURL(/\/vault\/restores\/[0-9a-f-]+$/);
      await expect(page.getByTestId("vault-restore")).toBeVisible();
      // The playlist exists now: with "Only what's missing" the preview leaves it as it is.
      await expect(page.getByTestId("vault-restore-item").filter({ hasText: name })).toBeVisible({ timeout: 120_000 });
      await expect(page.getByTestId("vault-restore-item").filter({ hasText: name })).toContainText("Exists now");
    } finally {
      await page.request.delete(`/api/v1/playlists/${id}`, { headers });
    }
  });

  test("starts a restore test, which passes or says why it can't run here", async ({ page }) => {
    test.setTimeout(300_000);
    await login(page);
    await page.goto("/vault/restore-tests");
    await expect(page.getByTestId("vault-restore-tests")).toBeVisible();
    // The section is labelled "Test a recovery point" too: open the picker itself.
    await page.getByRole("combobox", { name: "Recovery point", exact: true }).click();
    await page.getByRole("option").first().click();
    const started = page.waitForResponse((r) => r.url().endsWith("/vault/restore-tests") && r.request().method() === "POST");
    await page.getByTestId("vault-restore-test-run").click();
    expect((await started).status()).toBe(202);
    const row = page.getByTestId("vault-restore-test").first();
    await expect(row.getByText(/Passed|Failed|Couldn’t run here/)).toBeVisible({ timeout: 240_000 });
  });

  test("the other recovery pages open", async ({ page }) => {
    await login(page);
    for (const [path, testId] of [
      ["/vault/restores", "vault-restores"],
      ["/vault/revisions", "vault-revisions"],
      ["/vault/recovery-mode", "vault-recovery-mode"],
    ] as const) {
      await page.goto(path);
      await expect(page.getByTestId(testId)).toBeVisible();
    }
    // Outside recovery mode nobody sees the banner.
    await expect(page.getByTestId("vault-recovery-banner")).toHaveCount(0);
  });
});
