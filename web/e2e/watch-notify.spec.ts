import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";
import { login } from "./helpers";

/**
 * Phase 37 (Sonara Watch), WN: the release calendar's views (mocked: the test stack has no catalog), Upcoming releases
 * moving from Collections, the Notifications page, and a private calendar feed made, read anonymously and revoked.
 * Each test removes what it made and depends on nothing other specs leave behind.
 */

const TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"];
const RG = "0193a2b4-0000-7000-8000-0000000000e2";
const RG2 = "0193a2b4-0000-7000-8000-0000000000e3";

async function csrf(page: Page): Promise<string> {
  return (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "";
}

async function noSeriousViolations(page: Page, include: string) {
  await page.waitForTimeout(300);
  const result = await new AxeBuilder({ page }).withTags(TAGS).include(include).analyze();
  const blocking = result.violations.filter((v) => v.impact === "serious" || v.impact === "critical");
  expect(blocking.map((v) => `${v.id}: ${v.help}`)).toEqual([]);
}

function summary(over: Record<string, unknown> = {}) {
  return {
    release_group_id: RG,
    title: "E2E Night Drive",
    artist_name: "Nova Lines",
    artist_id: null,
    musicbrainz_artist_id: null,
    musicbrainz_release_group_id: null,
    primary_type: "album",
    secondary_types: [],
    date: "2031-03-12",
    date_precision: "day",
    date_confidence: "official",
    release_timezone: null,
    lifecycle: "scheduled",
    lifecycle_changed_at: null,
    announced_at: null,
    released_at: null,
    checked_at: null,
    genres: [],
    album_id: null,
    artwork_url: null,
    followed: true,
    monitored: false,
    owned: false,
    ...over,
  };
}

/** Answers the calendar with one dated release on 12 March 2031 and one known only to March, whatever the range. */
async function mockCalendar(page: Page) {
  await page.route("**/api/v1/watch/calendar?*", (route) => {
    const url = new URL(route.request().url());
    const start = url.searchParams.get("start") ?? "2031-03-01";
    const end = url.searchParams.get("end") ?? "2031-03-31";
    const inRange = start <= "2031-03-12" && "2031-03-12" <= end;
    return route.fulfill({
      json: {
        start,
        end,
        timezone: "UTC",
        days: inRange ? [{ day: "2031-03-12", releases: [summary()], videos: [], albums: [] }] : [],
        bands: start <= "2031-03-31" && "2031-03-01" <= end ? [{ precision: "month", label: "2031-03", releases: [summary({ release_group_id: RG2, title: "E2E Glass Rooms", date: "2031-03", date_precision: "month" })], albums: [] }] : [],
        local_only: false,
        videos_unavailable: false,
      },
    });
  });
  await page.route("**/api/v1/watch/reminders*", (route) => (route.request().method() === "GET" ? route.fulfill({ json: { items: [] } }) : route.fallback()));
}

test.describe("Sonara Watch: calendar, reminders and notifications", () => {
  test.beforeEach(async ({ page }) => {
    await login(page);
  });

  test("the release calendar's views, from the keyboard", async ({ page }) => {
    await page.clock.setFixedTime(new Date("2031-03-10T12:00:00Z"));
    await mockCalendar(page);
    await page.goto("/watch/calendar");
    const grid = page.getByRole("grid", { name: "March 2031" });
    await expect(grid).toBeVisible();
    await expect(grid.getByRole("gridcell", { name: /Wednesday 12 March 2031: 1 expected, E2E Night Drive/ })).toBeVisible();
    // Known only to the month: a band, never a day.
    await expect(page.getByTestId("calendar-band")).toContainText("Sometime in March 2031");
    await expect(grid).not.toContainText("E2E Glass Rooms");

    await grid.getByRole("gridcell", { name: /Monday 10 March 2031, today/ }).focus();
    await page.keyboard.press("ArrowRight");
    await page.keyboard.press("ArrowRight");
    await expect(grid.getByRole("gridcell", { name: /Wednesday 12 March 2031/ })).toBeFocused();
    await page.keyboard.press("Enter");
    await expect(page.getByTestId("calendar-selected-day")).toContainText("E2E Night Drive");
    await noSeriousViolations(page, '[data-testid="release-calendar-page"]');

    await page.keyboard.press("PageDown");
    await expect(page.getByRole("grid", { name: "April 2031" })).toBeVisible();
    await expect(page.getByRole("gridcell", { name: /Saturday 12 April 2031/ })).toBeFocused();

    for (const [view, title] of [
      ["Week", /April 2031/],
      ["Agenda", /April 2031/],
      ["Timeline", /The next 12 months/],
      ["Recently released", /The last 30 days/],
    ] as const) {
      await page.getByRole("button", { name: view, exact: true }).click();
      await expect(page.getByRole("button", { name: view, exact: true })).toHaveAttribute("aria-pressed", "true");
      await expect(page.getByTestId("calendar-title")).toHaveText(title);
      // the timeline lists the release ahead; nothing in the mock came out in the 30 days before 10 March
      if (view === "Timeline") await expect(page.getByTestId("calendar-timeline")).toContainText("E2E Night Drive");
      if (view === "Recently released") await expect(page.getByText("Nothing came out lately")).toBeVisible();
    }
  });

  test("the calendar works at phone width", async ({ page }) => {
    await page.clock.setFixedTime(new Date("2031-03-10T12:00:00Z"));
    await page.setViewportSize({ width: 360, height: 760 });
    await mockCalendar(page);
    await page.goto("/watch/calendar");
    // The month grid gives way to a list of the days with releases.
    await expect(page.getByTestId("upcoming-release").filter({ hasText: "E2E Night Drive" }).first()).toBeVisible();
    await expect(page.getByRole("grid")).toBeHidden();
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    expect(overflow).toBeLessThanOrEqual(1);
    await noSeriousViolations(page, '[data-testid="release-calendar-page"]');
  });

  test("upcoming releases moved from Collections to Watch", async ({ page }) => {
    await page.route("**/api/v1/watch/upcoming*", (route) => route.fulfill({ json: { items: [summary(), summary({ release_group_id: RG2, title: "E2E Glass Rooms", date: "2031-05", date_precision: "month" })] } }));
    await page.route("**/api/v1/watch/reminders*", (route) => (route.request().method() === "GET" ? route.fulfill({ json: { items: [] } }) : route.fallback()));
    await page.goto("/collections/upcoming");
    await expect(page).toHaveURL(/\/watch\/upcoming$/);
    const row = page.getByTestId("upcoming-release").filter({ hasText: "E2E Night Drive" });
    await expect(row.getByTestId("upcoming-date")).toHaveText("Expected 12 March 2031");
    await expect(page.getByTestId("upcoming-release").filter({ hasText: "E2E Glass Rooms" }).getByTestId("upcoming-date")).toHaveText("Expected in May 2031");
    await expect(row.getByRole("button", { name: "Remind me of E2E Night Drive" })).toBeVisible();
    await noSeriousViolations(page, '[data-testid="upcoming-releases-page"]');
  });

  test("the Notifications page shows reminders, choices and feeds", async ({ page }) => {
    await page.goto("/watch/notifications");
    await expect(page.getByTestId("watch-notifications-page")).toBeVisible();
    await expect(page.getByTestId("watch-events")).toBeVisible();
    await expect(page.getByTestId("watch-quiet-hours")).toBeVisible();
    await expect(page.getByTestId("calendar-feeds")).toBeVisible();
    await noSeriousViolations(page, '[data-testid="watch-notifications-page"]');
  });

  test("the release calendar opens as saved in the notification settings", async ({ page }) => {
    const headers = { "X-CSRF-Token": await csrf(page) };
    const before = ((await (await page.request.get("/api/v1/watch/preferences")).json()) as { calendar: Record<string, unknown> }).calendar;
    try {
      await page.request.put("/api/v1/watch/preferences", { data: { calendar: { ...before, followed_only: false, view: "month" } }, headers });
      await page.goto("/watch/notifications");
      const defaults = page.getByTestId("watch-calendar-defaults");
      await expect(defaults).toBeVisible();
      const saved = page.waitForResponse((r) => r.url().endsWith("/api/v1/watch/preferences") && r.request().method() === "PUT");
      await defaults.getByRole("switch", { name: "Only artists I follow" }).click();
      expect((await saved).status()).toBe(200);
      const prefs = (await (await page.request.get("/api/v1/watch/preferences")).json()) as { calendar: { followed_only: boolean; view: string } };
      expect(prefs.calendar).toMatchObject({ followed_only: true, view: "month" });
      await page.goto("/watch/calendar");
      await expect(page.getByRole("combobox", { name: "Whose releases" })).toContainText("Artists you follow");
    } finally {
      await page.request.put("/api/v1/watch/preferences", { data: { calendar: before }, headers });
    }
  });

  test("a calendar feed is shown once, readable without signing in, and revoked at once", async ({ page, playwright }) => {
    const name = `E2E feed ${Date.now()}`;
    await page.goto("/watch/notifications");
    const feeds = page.getByTestId("calendar-feeds");
    await feeds.getByRole("textbox", { name: "Name" }).fill(name);
    await feeds.getByRole("button", { name: "Make a calendar feed" }).click();
    const dialog = page.getByTestId("calendar-feed-created");
    await expect(dialog).toBeVisible();
    const address = (await dialog.getByTestId("calendar-feed-url").textContent())?.trim() ?? "";
    expect(address).toMatch(/\/api\/v1\/public\/calendar\/cal_[\w-]+\.ics$/);
    await dialog.getByRole("button", { name: "I’ve copied it" }).click();
    const row = feeds.getByTestId("calendar-feed").filter({ hasText: name });
    await expect(row).toBeVisible();
    await expect(row).not.toContainText(address.split("/").pop() ?? "");

    const anonymous = await playwright.request.newContext({ baseURL: new URL(page.url()).origin });
    const path = new URL(address).pathname;
    try {
      const ics = await anonymous.get(path);
      expect(ics.status()).toBe(200);
      expect(ics.headers()["content-type"]).toContain("text/calendar");
      const body = await ics.text();
      expect(body.startsWith("BEGIN:VCALENDAR\r\n")).toBe(true);
      expect(body).toContain("END:VCALENDAR");
      expect(body).not.toMatch(/\/api\/v1\/(stream|tracks|albums)/);

      await row.getByRole("button", { name: `Revoke ${name}` }).click();
      await page.getByRole("alertdialog").getByRole("button", { name: "Revoke" }).click();
      await expect(row).toContainText("Revoked");
      expect((await anonymous.get(path)).status()).toBe(404);
    } finally {
      await anonymous.dispose();
      // Remove it from the list (a revoked feed's second DELETE deletes it), whatever happened above.
      const list = (await (await page.request.get("/api/v1/watch/calendar-feeds")).json()) as { items: { id: string; name: string; revoked_at: string | null }[] };
      const headers = { "X-CSRF-Token": await csrf(page) };
      for (const f of list.items.filter((x) => x.name === name)) {
        if (!f.revoked_at) await page.request.delete(`/api/v1/watch/calendar-feeds/${f.id}`, { headers });
        await page.request.delete(`/api/v1/watch/calendar-feeds/${f.id}`, { headers });
      }
    }
  });
});
