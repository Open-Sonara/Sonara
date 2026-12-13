import { randomUUID } from "node:crypto";
import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";
import { deleteUserAccount, login, unique } from "./helpers";

/**
 * Phase 41 (Sonara Time Machine), foundation: the center opens from the user menu, the Overview shows what Sonara knows
 * about your listening (or says there's nothing yet), Time Machine can be pinned to the sidebar and unpinned, and a
 * person who turned Time Machine off sees why and turns it on again. Everything the spec changes (the pin, the switch)
 * is put back, so it depends on nothing other specs leave behind and leaves nothing behind.
 *
 * W1 (Overview, Timeline, On This Day, Soundtracks, Sessions, Settings, the privacy block): a throwaway listener gets
 * a past made of real library tracks (a Spotify extended streaming history uploaded through Sonara Migration, on
 * today's date four and eight years ago) and a few plays today, then walks the Overview, zooms the Timeline with the
 * keyboard, opens On This Day, makes and saves a soundtrack, opens a session, changes a setting and leaves a year out
 * of Time Machine and brings it back, with axe on every page. The listener (and everything they made) is deleted at
 * the end, and the migration's upload, source and plan are removed first.
 */

const TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"];

async function csrf(page: Page): Promise<string> {
  return (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "";
}

interface LibraryTrack {
  id: string;
  title: string;
  duration_ms: number;
  artists: { name: string }[];
  album: { title: string } | null;
}

async function axe(page: Page, selector: string) {
  await page.waitForTimeout(300);
  const result = await new AxeBuilder({ page }).withTags(TAGS).include(selector).analyze();
  expect(result.violations.filter((v) => v.impact === "serious" || v.impact === "critical").map((v) => `${v.id}: ${v.help}`)).toEqual([]);
}

/** Waits (up to two minutes) until none of the person's Time Machine jobs is queued or running. */
async function settle(page: Page) {
  const deadline = Date.now() + 120_000;
  while (Date.now() < deadline) {
    const response = await page.request.get("/api/v1/timemachine/jobs?active=true&limit=50");
    if (response.ok() && ((await response.json()) as { items: unknown[] }).items.length === 0) return;
    await page.waitForTimeout(1000);
  }
}

async function waitForMigration(page: Page, id: string, states: string[]) {
  const deadline = Date.now() + 120_000;
  let state = "unknown";
  while (Date.now() < deadline) {
    state = ((await (await page.request.get(`/api/v1/migration/jobs/${id}`)).json()) as { state: string }).state;
    if (states.includes(state)) return;
    if (state === "failed" || state === "cancelled") break;
    await page.waitForTimeout(1000);
  }
  throw new Error(`The migration ended up ${state}, not ${states.join(" or ")}.`);
}

async function setEnabled(page: Page, enabled: boolean) {
  const response = await page.request.put("/api/v1/timemachine/preferences", { data: { enabled }, headers: { "X-CSRF-Token": await csrf(page) } });
  expect(response.ok(), `PUT /timemachine/preferences enabled=${enabled}`).toBeTruthy();
}

test.describe("Sonara Time Machine", () => {
  test.beforeEach(async ({ page }) => {
    await login(page);
  });

  test("the overview opens from the user menu, pins to the sidebar and passes axe", async ({ page }) => {
    const overview = (await (await page.request.get("/api/v1/timemachine/overview")).json()) as { pinned: boolean };
    const wasPinned = overview.pinned;
    try {
      await page.getByTestId("user-menu-trigger").click();
      await page.getByRole("menuitem", { name: "Time Machine" }).click();
      await expect(page).toHaveURL(/\/time-machine$/);
      await expect(page.getByTestId("timemachine-shell")).toBeVisible();
      await expect(page.getByRole("navigation", { name: "Time Machine" }).getByRole("link", { name: "Overview" }).first()).toHaveAttribute("aria-current", "page");
      await expect(page.getByTestId("timemachine-coverage").or(page.getByText("Nothing to look back on yet"))).toBeVisible();
      await page.waitForTimeout(300);
      const result = await new AxeBuilder({ page }).withTags(TAGS).include('[data-testid="timemachine-shell"]').analyze();
      expect(result.violations.filter((v) => v.impact === "serious" || v.impact === "critical").map((v) => `${v.id}: ${v.help}`)).toEqual([]);

      const pin = page.getByTestId("timemachine-pin");
      await expect(pin).toHaveText(wasPinned ? /Unpin from sidebar/ : /Pin to sidebar/);
      await pin.click();
      await expect(pin).toHaveText(wasPinned ? /Pin to sidebar/ : /Unpin from sidebar/);
      await pin.click();
      await expect(pin).toHaveText(wasPinned ? /Unpin from sidebar/ : /Pin to sidebar/);
    } finally {
      const now = (await (await page.request.get("/api/v1/timemachine/overview")).json()) as { pinned?: boolean };
      if (now.pinned !== undefined && now.pinned !== wasPinned) {
        const headers = { "X-CSRF-Token": await csrf(page) };
        if (wasPinned) await page.request.put("/api/v1/me/library/pins?key=page%3Atime-machine", { headers });
        else await page.request.delete("/api/v1/me/library/pins?key=page%3Atime-machine", { headers });
      }
    }
  });

  test("turned off, it says so and turns on again", async ({ page }) => {
    try {
      await setEnabled(page, false);
      await page.goto("/time-machine");
      await expect(page.getByText("You turned Time Machine off")).toBeVisible();
      await page.getByTestId("timemachine-turn-on").click();
      await expect(page.getByTestId("timemachine-overview")).toBeVisible();
    } finally {
      await setEnabled(page, true);
    }
  });

  test("a listener's past: overview, timeline by keyboard, On This Day, a saved soundtrack, a session, settings and privacy", async ({ page, browser, baseURL }) => {
    test.setTimeout(420_000);
    const adminHeaders = { "X-CSRF-Token": await csrf(page) };
    const providers = (await (await page.request.get("/api/v1/migration/providers")).json()) as { items: { id: string; available: boolean }[] };
    test.skip(!providers.items.find((p) => p.id === "spotify_export")?.available, "Spotify data exports can't be imported on this server.");
    const all = ((await (await page.request.get("/api/v1/tracks?sort=title&limit=200")).json()) as { items: LibraryTrack[] }).items;
    const seen = new Map<string, number>();
    for (const t of all) seen.set(t.title.toLowerCase(), (seen.get(t.title.toLowerCase()) ?? 0) + 1);
    const tracks = all.filter((t) => seen.get(t.title.toLowerCase()) === 1 && t.artists[0] && t.duration_ms > 30_000).slice(0, 3);
    test.skip(tracks.length < 3, "Needs three tracks with distinct titles. Set E2E_LIBRARY_PATH when running the setup project.");
    const roles = ((await (await page.request.get("/api/v1/roles")).json()) as { items: { code: string; permissions: string[] }[] }).items;
    const role = roles.find((r) => r.code === "user" && r.permissions.includes("library.stream") && r.permissions.includes("migration.use"));
    test.skip(!role, "Needs the user role with streaming and Migration.");

    const username = unique("tm-listener");
    const password = "e2e time machine passphrase";
    const created = await page.request.post("/api/v1/users", { data: { username, password, display_name: "Time Machine Listener", roles: [role!.code] }, headers: adminHeaders });
    expect(created.ok(), await created.text()).toBeTruthy();
    const listener = (await created.json()) as { id: string };
    const context = await browser.newContext({ baseURL, viewport: { width: 1280, height: 900 } });
    const p = await context.newPage();
    const made = { upload: null as string | null, source: null as string | null, plan: null as string | null };

    try {
      await login(p, username, password);
      const headers = { "X-CSRF-Token": await csrf(p) };
      const first = await p.request.get("/api/v1/timemachine/on-this-day");
      test.skip(first.status() === 409, "Time Machine is off on this server.");
      const today = ((await first.json()) as { today: string }).today;
      const [year, month, date] = today.split("-");
      // Four and eight years back are leap years when this one is, so the date exists in both.
      const years = [Number(year) - 4, Number(year) - 8];
      const day = `${years[0]}-${month}-${date}`;

      // The past: each track once at midday on today's date in both years, as Spotify writes its extended history.
      const history = years.flatMap((y) =>
        tracks.map((t, i) => ({
          ts: `${y}-${month}-${date}T12:${String(10 + i * 6).padStart(2, "0")}:00Z`,
          ms_played: t.duration_ms,
          master_metadata_track_name: t.title,
          master_metadata_album_artist_name: t.artists[0].name,
          master_metadata_album_album_name: t.album?.title ?? null,
          spotify_track_uri: null,
          reason_end: "trackdone",
          skipped: false,
        })),
      );
      const uploaded = await p.request.post("/api/v1/migration/uploads", {
        multipart: { file: { name: "Streaming_History_Audio_e2e_0.json", mimeType: "application/json", buffer: Buffer.from(JSON.stringify(history)) } },
        headers,
      });
      expect(uploaded.status(), await uploaded.text()).toBe(201);
      made.upload = ((await uploaded.json()) as { id: string }).id;
      const source = await p.request.post("/api/v1/migration/sources", { data: { adapter: "spotify_export", name: unique("E2E Spotify history"), upload_ids: [made.upload] }, headers });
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

      // And today: the three tracks back to back half an hour ago (one session).
      let at = Date.now() - 40 * 60_000;
      for (const t of tracks) {
        const res = await p.request.post("/api/v1/playback/events", {
          data: { client_event_id: randomUUID(), track_id: t.id, started_at: new Date(at).toISOString(), played_ms: t.duration_ms, final: true },
          headers,
        });
        expect(res.ok(), await res.text()).toBeTruthy();
        at += t.duration_ms + 5_000;
      }

      // Overview: On This Day and the years strip (the first look builds the counts; wait for that work to finish).
      await p.goto("/time-machine");
      await expect(p.getByTestId("timemachine-overview")).toBeVisible();
      await expect
        .poll(async () => ((await (await p.request.get("/api/v1/timemachine/on-this-day")).json()) as { years: { year: number }[] }).years.map((y) => y.year), { timeout: 90_000 })
        .toEqual(expect.arrayContaining(years));
      await settle(p);
      await p.reload();
      await expect(p.getByTestId("timemachine-on-this-day")).toBeVisible();
      await expect(p.getByTestId("timemachine-on-this-day-summary")).toBeVisible();
      await axe(p, '[data-testid="timemachine-shell"]');

      // Timeline: from the year in the strip, down to the day with the keyboard (Enter selects, Enter again opens).
      await p.getByTestId("timemachine-years").getByRole("link", { name: new RegExp(`^${years[0]}\\b`) }).click();
      await expect(p).toHaveURL(new RegExp(`/time-machine/timeline\\?view=year&at=${years[0]}`));
      const grid = p.getByTestId("timeline-grid");
      await expect(grid).toBeVisible();
      await grid.locator('[tabindex="0"]').focus();
      for (let i = 1; i < Number(month); i++) await p.keyboard.press("ArrowDown");
      for (let i = 1; i < Number(date); i++) await p.keyboard.press("ArrowRight");
      await expect(grid.locator(`[data-cell="day:${day}"]`)).toBeFocused();
      await p.keyboard.press("Enter");
      await expect(p).toHaveURL(new RegExp(`period=day(%3A|:)${day}`));
      await expect(p.getByTestId("timeline-stats")).toContainText(tracks[0].title);
      await axe(p, '[data-testid="timemachine-shell"]');
      await p.keyboard.press("Enter");
      await expect(p).toHaveURL(new RegExp(`view=day&at=${day}`));
      await expect(p.getByTestId("timeline-stats")).toContainText(tracks[0].title);
      await p.getByTestId("timeline-table-toggle").getByText("Show as a table").click();
      await expect(p.getByTestId("timeline-table")).toBeVisible();
      await axe(p, '[data-testid="timemachine-shell"]');

      // On This Day: both years, newest first, with what was played.
      await p.goto("/time-machine/on-this-day");
      await expect(p.getByTestId("otd-year")).toHaveCount(2);
      await expect(p.getByTestId("otd-year").first()).toContainText(String(years[0]));
      await expect(p.getByTestId("otd-year").first()).toContainText(tracks[0].title);
      await expect(p.getByTestId("otd-year").nth(1)).toContainText(String(years[1]));
      await axe(p, '[data-testid="timemachine-shell"]');

      // A soundtrack of that day, made and saved as a playlist.
      const mixName = unique("E2E soundtrack");
      await p.goto(`/time-machine/soundtracks/new?strategy=most_played&period=${encodeURIComponent(`day:${day}`)}`);
      await expect(p.getByTestId("mix-generator")).toBeVisible();
      await expect(p.getByTestId("mix-strategy-most_played")).toBeChecked();
      await axe(p, '[data-testid="timemachine-shell"]');
      await p.getByTestId("mix-generator").getByTestId("mix-name").fill(mixName);
      await p.getByTestId("mix-generate").click();
      await expect(p).toHaveURL(/\/time-machine\/soundtracks\/[0-9a-f-]{36}$/, { timeout: 30_000 });
      await expect(p.getByTestId("mix-items")).toContainText(tracks[0].title, { timeout: 90_000 });
      await axe(p, '[data-testid="timemachine-shell"]');
      await p.getByTestId("mix-page").getByTestId("timemachine-save-playlist").click();
      const dialog = p.getByRole("dialog", { name: "Save as playlist" });
      await dialog.getByRole("textbox", { name: /^Name/ }).fill(unique("E2E soundtrack playlist"));
      await dialog.getByTestId("timemachine-save-submit").click();
      await expect(p.getByTestId("mix-save-report")).toBeVisible();
      await p.goto("/time-machine/soundtracks");
      await expect(p.getByTestId("mix-row").filter({ hasText: mixName })).toHaveCount(1);

      // Sessions: today's comes first; it opens with its recordings.
      await p.goto("/time-machine/sessions");
      await expect(p.getByTestId("session-row").first()).toBeVisible();
      await axe(p, '[data-testid="timemachine-shell"]');
      await p.getByTestId("session-row").first().getByRole("link").first().click();
      await expect(p).toHaveURL(/\/time-machine\/sessions\/[0-9a-f-]{36}/);
      await expect(p.getByTestId("session-items")).toContainText(tracks[2].title);
      await axe(p, '[data-testid="timemachine-shell"]');

      // Settings: a preference saved; the server's settings are for administrators only.
      await p.goto("/time-machine/settings");
      await expect(p.getByTestId("tm-preferences")).toBeVisible();
      await expect(p.getByTestId("tm-server-settings")).toHaveCount(0);
      await p.getByTestId("tm-pref-notifications").click();
      await p.getByTestId("tm-pref-save").click();
      await expect(p.getByText("Time Machine settings saved")).toBeVisible();
      await axe(p, '[data-testid="timemachine-shell"]');

      // Privacy: leave the older year out of Time Machine, then bring it back.
      await p.goto("/settings/privacy");
      const privacy = p.getByTestId("tm-privacy");
      await expect(privacy).toBeVisible();
      await privacy.getByTestId("tm-exclusion-start").fill(String(years[1]));
      await privacy.getByTestId("tm-exclusion-add").click();
      await expect(p.getByText("Those dates are left out of Time Machine")).toBeVisible();
      await expect(privacy.getByTestId("tm-exclusion")).toHaveCount(1);
      await axe(p, '[data-testid="tm-privacy"]');
      await privacy.getByTestId("tm-exclusion").getByRole("button", { name: /^Bring back/ }).click();
      await expect(privacy.getByTestId("tm-exclusion")).toHaveCount(0);
    } finally {
      const headers = { "X-CSRF-Token": await csrf(p) };
      if (made.upload) await p.request.delete(`/api/v1/migration/uploads/${made.upload}`, { headers });
      if (made.plan) await p.request.delete(`/api/v1/migration/plans/${made.plan}`, { headers });
      if (made.source) await p.request.delete(`/api/v1/migration/sources/${made.source}`, { headers });
      await context.close();
      await deleteUserAccount(page.request, listener.id, adminHeaders);
    }
  });
});
