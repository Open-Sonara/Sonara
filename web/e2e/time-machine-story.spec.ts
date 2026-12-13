import { deflateSync } from "node:zlib";
import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";
import { ADMIN, deleteUserAccount, login, unique } from "./helpers";

/**
 * Phase 41 (Sonara Time Machine), W3: your story. A throwaway listener imports two years of history (a Spotify data
 * export: one artist the first year, another the next), finds their listening eras and opens one, compares the two
 * years, adds a life chapter and writes a memory with an image, shares the memory with the admin (who reads it under
 * Shared with me, without the note the listener left out) and stops sharing it. Axe runs on every page. The listener,
 * with everything they made, and the import's upload, source and plan are removed at the end.
 */

const TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"];

interface LibraryTrack {
  id: string;
  title: string;
  duration_ms: number;
  artists: { id: string; name: string }[];
  album: { title: string } | null;
}

async function csrf(page: Page): Promise<string> {
  return (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "";
}

async function axe(page: Page, selector: string) {
  await page.waitForTimeout(300);
  const result = await new AxeBuilder({ page }).withTags(TAGS).include(selector).analyze();
  expect(result.violations.filter((v) => v.impact === "serious" || v.impact === "critical").map((v) => `${v.id}: ${v.help}`)).toEqual([]);
}

async function waitForMigration(page: Page, id: string, states: string[]) {
  await expect
    .poll(async () => ((await (await page.request.get(`/api/v1/migration/jobs/${id}`)).json()) as { state: string }).state, { timeout: 180_000, intervals: [1000, 2000, 3000] })
    .toMatch(new RegExp(`^(${states.join("|")})$`));
}

/** A small PNG (an image the server decodes; at least 16 px). */
function png(size = 48): Buffer {
  const crcTable = Array.from({ length: 256 }, (_, n) => {
    let c = n;
    for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
    return c >>> 0;
  });
  const crc = (buf: Buffer) => {
    let c = 0xffffffff;
    for (const b of buf) c = crcTable[(c ^ b) & 0xff] ^ (c >>> 8);
    return (c ^ 0xffffffff) >>> 0;
  };
  const chunk = (type: string, data: Buffer) => {
    const len = Buffer.alloc(4);
    len.writeUInt32BE(data.length);
    const body = Buffer.concat([Buffer.from(type, "ascii"), data]);
    const sum = Buffer.alloc(4);
    sum.writeUInt32BE(crc(body));
    return Buffer.concat([len, body, sum]);
  };
  const ihdr = Buffer.alloc(13);
  ihdr.writeUInt32BE(size, 0);
  ihdr.writeUInt32BE(size, 4);
  ihdr[8] = 8; // bit depth
  ihdr[9] = 2; // RGB
  const row = Buffer.concat([Buffer.from([0]), Buffer.alloc(size * 3, 0)]);
  for (let x = 0; x < size; x++) row.set([69, 122, 255], 1 + x * 3);
  const raw = Buffer.concat(Array.from({ length: size }, () => row));
  return Buffer.concat([Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]), chunk("IHDR", ihdr), chunk("IDAT", deflateSync(raw)), chunk("IEND", Buffer.alloc(0))]);
}

test.describe("Sonara Time Machine: your story", () => {
  test.beforeEach(async ({ page }) => {
    await login(page);
  });

  test("eras, a comparison of two years, a chapter, and a memory with an image shared with someone else and taken back", async ({ page, browser, baseURL }) => {
    test.setTimeout(600_000);
    const adminHeaders = { "X-CSRF-Token": await csrf(page) };
    test.skip((await page.request.get("/api/v1/timemachine/shared-with-me?limit=1")).status() === 409, "Time Machine is off for the admin or on this server.");
    const adminShares = (await (await page.request.get("/api/v1/timemachine/shares?limit=1")).json()) as { allow_sharing?: boolean };
    test.skip(adminShares.allow_sharing === false, "Sharing is turned off on this server.");
    const providers = (await (await page.request.get("/api/v1/migration/providers")).json()) as { items: { id: string; available: boolean }[] };
    test.skip(!providers.items.find((p) => p.id === "spotify_export")?.available, "Spotify data exports can't be imported on this server.");
    const all = ((await (await page.request.get("/api/v1/tracks?sort=title&limit=200")).json()) as { items: LibraryTrack[] }).items;
    const titles = new Map<string, number>();
    for (const t of all) titles.set(t.title.toLowerCase(), (titles.get(t.title.toLowerCase()) ?? 0) + 1);
    const candidates = all.filter((t) => titles.get(t.title.toLowerCase()) === 1 && t.artists[0] && t.duration_ms > 30_000);
    const first = candidates[0];
    const second = candidates.find((t) => first && t.artists[0].id !== first.artists[0].id);
    test.skip(!first || !second, "Needs two tracks with distinct titles by different artists. Set E2E_LIBRARY_PATH when running the setup project.");
    const roles = ((await (await page.request.get("/api/v1/roles")).json()) as { items: { code: string; permissions: string[] }[] }).items;
    const role = roles.find((r) => r.code === "user" && ["library.stream", "migration.use", "playlists.create"].every((p) => r.permissions.includes(p)));
    test.skip(!role, "Needs the user role with streaming, Migration and playlists.");

    const username = unique("tm-story");
    const password = "e2e time machine story passphrase";
    const displayName = "Time Machine Storyteller";
    const created = await page.request.post("/api/v1/users", { data: { username, password, display_name: displayName, roles: [role!.code] }, headers: adminHeaders });
    expect(created.ok(), await created.text()).toBeTruthy();
    const listener = (await created.json()) as { id: string };
    const context = await browser.newContext({ baseURL, viewport: { width: 1280, height: 900 } });
    const p = await context.newPage();
    const made = { upload: null as string | null, source: null as string | null, plan: null as string | null, chapter: null as string | null, memory: null as string | null };

    try {
      await login(p, username, password);
      const headers = { "X-CSRF-Token": await csrf(p) };
      const own = await p.request.get("/api/v1/timemachine/eras");
      test.skip(own.status() === 409, "Time Machine is off on this server.");

      // Two full years, a few years back: every other day at midday, the first artist one year and the second the next.
      const now = new Date().getFullYear();
      const [yearA, yearB] = [now - 3, now - 2];
      const history: Record<string, unknown>[] = [];
      for (let day = new Date(Date.UTC(yearA, 0, 1)); day.getUTCFullYear() <= yearB; day = new Date(day.getTime() + 2 * 86_400_000)) {
        const t = day.getUTCFullYear() === yearA ? first! : second!;
        history.push({
          ts: `${day.toISOString().slice(0, 10)}T12:00:00Z`,
          ms_played: t.duration_ms,
          master_metadata_track_name: t.title,
          master_metadata_album_artist_name: t.artists[0].name,
          master_metadata_album_album_name: t.album?.title ?? null,
          spotify_track_uri: null,
          reason_end: "trackdone",
          skipped: false,
        });
      }
      const uploaded = await p.request.post("/api/v1/migration/uploads", {
        multipart: { file: { name: "Streaming_History_Audio_e2e_story_0.json", mimeType: "application/json", buffer: Buffer.from(JSON.stringify(history)) } },
        headers,
      });
      expect(uploaded.status(), await uploaded.text()).toBe(201);
      made.upload = ((await uploaded.json()) as { id: string }).id;
      const source = await p.request.post("/api/v1/migration/sources", { data: { adapter: "spotify_export", name: unique("E2E story history"), upload_ids: [made.upload] }, headers });
      expect(source.status(), await source.text()).toBe(201);
      made.source = ((await source.json()) as { id: string }).id;
      const plan = await p.request.post("/api/v1/migration/plans", { data: { source_id: made.source, categories: { history: { enabled: true } } }, headers });
      expect(plan.status(), await plan.text()).toBe(201);
      made.plan = ((await plan.json()) as { id: string }).id;
      const job = await p.request.post("/api/v1/migration/jobs", { data: { plan_id: made.plan, kind: "import" }, headers });
      expect(job.ok(), await job.text()).toBeTruthy();
      const jobId = ((await job.json()) as { id: string }).id;
      await waitForMigration(p, jobId, ["ready"]);
      const preview = (await (await p.request.get(`/api/v1/migration/jobs/${jobId}/preview`)).json()) as { fingerprint: string };
      const approved = await p.request.post(`/api/v1/migration/jobs/${jobId}/approve`, { data: { preview_fingerprint: preview.fingerprint }, headers });
      expect(approved.status(), await approved.text()).toBe(202);
      await waitForMigration(p, jobId, ["completed", "completed_with_errors"]);

      // Listening eras: run the analysis from the page and wait for what it finds (it waits for the counts first).
      await p.goto("/time-machine/eras");
      await expect(p.getByTestId("timemachine-eras")).toBeVisible();
      await axe(p, '[data-testid="timemachine-shell"]');
      await p.getByTestId("timemachine-era-analyze").click();
      const rows = p.getByTestId("timemachine-era-row");
      await expect(rows.first()).toBeVisible({ timeout: 300_000 });
      await expect(p.getByTestId("timemachine-era-strip")).toBeVisible();
      await expect(p.getByTestId("timemachine-era-analyze")).toHaveText(/Analyze again/);
      await axe(p, '[data-testid="timemachine-shell"]');

      // An era: what it rests on and how it went, with Keep for a proposal.
      const eraLink = rows.first().getByRole("link").first();
      const eraTitle = ((await eraLink.textContent()) ?? "").trim();
      await eraLink.click();
      await expect(p).toHaveURL(/\/time-machine\/eras\/[0-9a-f-]{36}$/);
      const era = p.getByTestId("timemachine-era");
      await expect(era.getByRole("heading", { level: 2, name: eraTitle })).toBeVisible();
      await axe(p, '[data-testid="timemachine-shell"]');

      // Taste evolution: the two years side by side, artists and listening frequency, each with its table.
      await p.goto(`/time-machine/evolution?periods=year:${yearA},year:${yearB}&dimensions=artists,frequency`);
      await expect(p.getByTestId("timemachine-comparison")).toBeVisible({ timeout: 60_000 });
      await expect(p.getByTestId("timemachine-compare-period")).toHaveCount(2);
      const artists = p.getByTestId("timemachine-compare-dimension-artists");
      await expect(artists).toContainText(first!.artists[0].name);
      await expect(artists).toContainText(second!.artists[0].name);
      await expect(p.getByTestId("timemachine-compare-dimension-frequency").getByRole("table")).toBeAttached();
      await axe(p, '[data-testid="timemachine-shell"]');

      // A life chapter over both years.
      const chapterName = unique("Story chapter");
      await p.goto("/time-machine/chapters");
      await expect(p.getByTestId("timemachine-chapters")).toBeVisible();
      await p.getByTestId("timemachine-chapter-create").click();
      const chapterForm = p.getByTestId("timemachine-chapter-form");
      await chapterForm.getByTestId("timemachine-chapter-title").fill(chapterName);
      await chapterForm.getByTestId("timemachine-chapter-start").fill(String(yearA));
      await chapterForm.getByTestId("timemachine-chapter-end").fill(String(yearB));
      await axe(p, '[data-testid="timemachine-chapter-form"]');
      await chapterForm.getByTestId("timemachine-chapter-save").click();
      await expect(p).toHaveURL(/\/time-machine\/chapters\/[0-9a-f-]{36}$/);
      made.chapter = p.url().split("/").at(-1) ?? null;
      await expect(p.getByTestId("timemachine-chapter").getByRole("heading", { level: 2, name: chapterName })).toBeVisible();
      await axe(p, '[data-testid="timemachine-shell"]');

      // A memory with a date, a note and an image of the listener's own.
      const memoryTitle = unique("Story memory");
      const note = "We played it on every drive that summer.";
      await p.goto("/time-machine/memories");
      await expect(p.getByTestId("timemachine-memories")).toBeVisible();
      await p.getByTestId("timemachine-memory-write").click();
      const memoryForm = p.getByTestId("timemachine-memory-form");
      await memoryForm.getByTestId("timemachine-memory-title").fill(memoryTitle);
      await memoryForm.getByTestId("timemachine-memory-note").fill(note);
      await memoryForm.getByRole("radio", { name: "A date" }).click();
      await memoryForm.getByTestId("timemachine-memory-date").fill(`${yearA}-07`);
      await expect(memoryForm.getByText(`Reads “July ${yearA}”.`)).toBeVisible();
      await memoryForm.getByTestId("timemachine-image-input").setInputFiles({ name: "summer.png", mimeType: "image/png", buffer: png() });
      await expect(memoryForm.getByTestId("timemachine-image-preview")).toBeVisible();
      await axe(p, '[data-testid="timemachine-memory-form"]');
      await memoryForm.getByTestId("timemachine-memory-save").click();
      await expect(p).toHaveURL(/\/time-machine\/memories\/[0-9a-f-]{36}$/);
      made.memory = p.url().split("/").at(-1) ?? null;
      const memory = p.getByTestId("timemachine-memory");
      await expect(memory).toContainText(note);
      await expect(memory.getByTestId("timemachine-memory-image")).toBeVisible();
      await axe(p, '[data-testid="timemachine-shell"]');

      // Share it with the admin: the preview leaves the note out by default; it shows exactly what they'll get.
      await memory.getByTestId("timemachine-share").click();
      const dialog = p.getByTestId("timemachine-share-dialog");
      const sharePreview = dialog.getByTestId("timemachine-share-preview");
      await expect(sharePreview).toContainText(memoryTitle);
      await expect(sharePreview).not.toContainText(note);
      await dialog.getByTestId("timemachine-share-search").fill(ADMIN.username);
      await dialog.getByTestId("timemachine-share-person").filter({ hasText: `@${ADMIN.username}` }).click();
      await axe(p, '[data-testid="timemachine-share-dialog"]');
      await dialog.getByTestId("timemachine-share-submit").click();
      await expect(dialog.getByTestId("timemachine-share-row")).toHaveCount(1);
      await p.keyboard.press("Escape");
      await expect(dialog).toBeHidden();

      // The admin reads it under Shared with me: who shared it, without the note.
      await page.goto("/time-machine/shared");
      const item = page.getByTestId("timemachine-shared-item").filter({ hasText: memoryTitle });
      await expect(item).toContainText(displayName);
      await axe(page, '[data-testid="timemachine-shell"]');
      await item.click();
      await expect(page).toHaveURL(/\/time-machine\/shared\/[0-9a-f-]{36}$/);
      const shared = page.getByTestId("timemachine-shared-view");
      await expect(shared).toContainText(`Shared with you by ${displayName}`);
      await expect(shared.getByRole("heading", { level: 2, name: memoryTitle })).toBeVisible();
      await expect(shared).not.toContainText(note);
      await axe(page, '[data-testid="timemachine-shell"]');

      // Stop sharing: the admin's copy is gone.
      await memory.getByTestId("timemachine-share").click();
      await dialog.getByRole("button", { name: /^Stop sharing with/ }).click();
      await expect(dialog.getByTestId("timemachine-share-row")).toHaveCount(0);
      await p.keyboard.press("Escape");
      await page.reload();
      await expect(page.getByText("This share isn’t available")).toBeVisible();
      await page.goto("/time-machine/shared");
      await expect(page.getByTestId("timemachine-shared-item").filter({ hasText: memoryTitle })).toHaveCount(0);
    } finally {
      const headers = { "X-CSRF-Token": await csrf(p) };
      if (made.memory) await p.request.delete(`/api/v1/timemachine/memories/${made.memory}`, { headers });
      if (made.chapter) await p.request.delete(`/api/v1/timemachine/chapters/${made.chapter}`, { headers });
      if (made.upload) await p.request.delete(`/api/v1/migration/uploads/${made.upload}`, { headers });
      if (made.plan) await p.request.delete(`/api/v1/migration/plans/${made.plan}`, { headers });
      if (made.source) await p.request.delete(`/api/v1/migration/sources/${made.source}`, { headers });
      await context.close();
      await deleteUserAccount(page.request, listener.id, adminHeaders);
    }
  });
});
