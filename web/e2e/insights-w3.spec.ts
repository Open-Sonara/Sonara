import { randomUUID } from "node:crypto";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import AxeBuilder from "@axe-core/playwright";
import { expect, test, type APIResponse, type Page, type Route } from "@playwright/test";
import { deleteUserAccount, findAlbum, login, unique, waitForLibrary } from "./helpers";

/**
 * Phase 43 (Sonara Insights), the pages about the library, the server and one's devices. Against the real server: every page
 * opens without a failing part, fits a phone and passes axe in light and dark; the library is counted again and a check's
 * number is the number of tracks behind it; a list becomes a playlist; a listener sees only their own devices and none of the
 * server's pages. Answered here, because the test server has no cloud storage: costs, and what happens when a part fails.
 * What a test makes is deleted at its end; a page's numbers depend on nothing another spec left behind.
 */

const TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"];
const SERVER_PAGES = ["storage", "bandwidth", "costs", "acquisition", "automation", "server"] as const;
/** Every address of these pages, and what is there once it has loaded. */
const PAGES: [path: string, testId: string][] = [
  ["/insights/library", "insights-library-contents"],
  ["/insights/library/completeness", "insights-library-completeness"],
  ["/insights/library/played", "insights-library-played"],
  ["/insights/quality", "insights-quality"],
  ["/insights/devices", "insights-devices"],
  ...SERVER_PAGES.map((p): [string, string] => [`/insights/${p}`, `insights-${p}`]),
  ["/insights/library/tracks?check=recently_added", "insights-check"],
  ["/insights/library/details?of=library&by=genre", "insights-details"],
  ["/insights/storage/details?of=storage&by=category", "insights-details"],
];

async function headersFor(page: Page): Promise<Record<string, string>> {
  return { "X-CSRF-Token": (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "" };
}

async function body<T>(response: APIResponse): Promise<T> {
  expect(response.ok(), `${response.url()}: ${response.status()} ${await response.text()}`).toBeTruthy();
  return (await response.json()) as T;
}

/** Loaded: nothing says that it is loading, and no part failed. */
async function settled(page: Page, testId: string) {
  await expect(page.getByTestId(testId)).toBeVisible({ timeout: 30_000 });
  await expect(page.getByTestId("insights-shell").locator("[aria-busy=true]")).toHaveCount(0, { timeout: 30_000 });
  await expect(page.getByTestId("insights-shell").getByRole("alert")).toHaveCount(0);
}

async function violations(page: Page): Promise<string[]> {
  await page.waitForTimeout(300); // Radix animations
  const result = await new AxeBuilder({ page }).withTags(TAGS).include("[data-testid=insights-shell]").analyze();
  return result.violations.filter((v) => v.impact === "serious" || v.impact === "critical").map((v) => `${v.id}: ${v.nodes.slice(0, 3).map((n) => n.target.join(" ")).join(" | ")}`);
}

interface Counted {
  state: string;
  counting: boolean;
  computed_at: string | null;
}
interface Health extends Counted {
  groups: { checks: { key: string; label: string; found: number }[] }[];
}

/** The library's numbers come from a count a job makes; on a fresh server the first may not be done. */
async function counted(page: Page, after: string | null = null): Promise<string> {
  let last: Counted | null = null;
  await expect
    .poll(
      async () => {
        last = await body<Counted>(await page.request.get("/api/v1/insights/library"));
        return last.state === "ready" && !last.counting && last.computed_at !== null && (after === null || Date.parse(last.computed_at) > Date.parse(after));
      },
      { timeout: 120_000, intervals: [1000, 2000], message: "the library should be counted" },
    )
    .toBe(true);
  return last!.computed_at!;
}

test.describe("Insights: library, server and devices", () => {
  test("counts the library again, and a check's number is the number of tracks behind it", async ({ page }) => {
    test.setTimeout(300_000);
    await login(page);
    const tracks = await waitForLibrary(page.request);
    test.skip(tracks < 1, "Needs music. Set E2E_LIBRARY_PATH when running the setup project.");
    const headers = await headersFor(page);

    await page.goto("/insights/library?period=last_30");
    await expect(page.getByRole("heading", { level: 2, name: "Library" })).toBeVisible();
    const again = page.getByTestId("library-check-again");
    await expect(again).toBeEnabled({ timeout: 120_000 }); // a count may be running already
    const before = (await body<Counted>(await page.request.get("/api/v1/insights/library"))).computed_at;
    await again.click();
    await expect(page.getByText("Counting the library", { exact: true })).toBeVisible();
    const computed = await counted(page, before);
    await page.reload();
    await settled(page, "insights-library-contents");
    await expect(page.getByTestId("library-counted").locator("time").first()).toHaveAttribute("datetime", computed);
    await expect(page.getByTestId("library-numbers")).toBeVisible();

    // The tabs keep the period, and the back button leads back
    await page.getByRole("navigation", { name: "Library" }).getByRole("link", { name: "Completeness" }).click();
    await expect(page).toHaveURL(/\/insights\/library\/completeness\?period=last_30$/);
    await settled(page, "insights-library-completeness");

    // A check with tracks: its number, its heading and the list say the same
    const health = await body<Health>(await page.request.get("/api/v1/insights/library/health?days=90"));
    const check = health.groups.flatMap((g) => g.checks).find((c) => c.found > 0);
    if (check) {
      const row = page.getByTestId(`check-${check.key}`);
      await row.getByRole("link").click();
      await expect(page).toHaveURL(new RegExp(`/insights/library/tracks\\?.*check=${check.key}`));
      await expect(page.getByRole("heading", { level: 2, name: check.label, exact: true })).toBeVisible();
      const shown = page.getByTestId("insights-tracks").getByRole("status").first();
      const number = check.found.toLocaleString("en-US");
      await expect(shown).toHaveText(new RegExp(`^(\\d+ of )?${number} tracks?$`));
      await page.goBack();
      await settled(page, "insights-library-completeness");
    }

    // A list becomes a playlist, which is deleted again
    await page.goto("/insights/library/details?of=library");
    await settled(page, "insights-details");
    const name = unique("insights-w3");
    await page.getByTestId("insights-save-playlist").click();
    const dialog = page.getByRole("dialog", { name: "Save as playlist" });
    await dialog.getByLabel("Name").fill(name);
    await dialog.getByTestId("insights-save-submit").click();
    await expect(dialog).toHaveCount(0);
    const made = (await body<{ playlists: { id: string; name: string; entry_count: number }[] }>(await page.request.get("/api/v1/playlists"))).playlists.find((p) => p.name === name);
    try {
      expect(made, "the playlist should be there").toBeTruthy();
      expect(made!.entry_count).toBeGreaterThan(0);
      await expect(page.getByTestId("insights-save-playlist")).toBeFocused();
    } finally {
      if (made) await page.request.delete(`/api/v1/playlists/${made.id}`, { headers });
    }
  });

  for (const theme of ["light", "dark"] as const) {
    test(`every page opens, fits a phone and passes axe (${theme})`, async ({ page }) => {
      test.setTimeout(300_000);
      await page.emulateMedia({ colorScheme: theme, reducedMotion: "reduce" });
      await login(page);
      await counted(page);
      const found: string[] = [];
      for (const [path, testId] of PAGES) {
        await page.setViewportSize({ width: 1280, height: 900 });
        await page.goto(`${path}${path.includes("?") ? "&" : "?"}period=last_30&compare=previous`);
        await settled(page, testId);
        found.push(...(await violations(page)).map((v) => `${path}: ${v}`));
        await page.setViewportSize({ width: 360, height: 740 });
        await page.waitForTimeout(200);
        const [content, window] = await page.evaluate(() => [document.documentElement.scrollWidth, document.documentElement.clientWidth]);
        if (content > window) found.push(`${path}: scrolls sideways at 360 px (${content})`);
      }
      expect(found, found.join("\n")).toEqual([]);
    });
  }

  test("the period and a way to look at it are in the address, and the pages that manage something lead here and back", async ({ page }) => {
    await login(page);
    await page.goto("/settings/storage");
    await page.getByTestId("insights-link-storage").click();
    await expect(page).toHaveURL(/\/insights\/storage$/);
    await settled(page, "insights-storage");
    await page.getByTestId("insights-period").click();
    await page.getByRole("option", { name: "Last 90 days" }).click();
    await expect(page).toHaveURL(/period=last_90/);

    // Another way to look at what is stored is a choice in the address, too; a reload keeps both
    const now = page.getByTestId("storage-now");
    const choice = now.getByRole("radio", { name: "Location", exact: true });
    await choice.click();
    await expect(choice).toBeChecked();
    const address = page.url();
    await page.reload();
    await settled(page, "insights-storage");
    expect(page.url()).toBe(address);
    await expect(choice).toBeChecked();
    await expect(page.getByTestId("insights-period")).toContainText("Last 90 days");

    // The other pages keep the period
    await page.getByRole("navigation", { name: "Insights", exact: true }).getByRole("link", { name: "Bandwidth" }).click();
    await expect(page).toHaveURL(/\/insights\/bandwidth\?.*period=last_90/);
    await settled(page, "insights-bandwidth");
    await page.goto("/insights/storage");
    await page.getByTestId("insights-storage").getByRole("link", { name: "Open Storage" }).click();
    await expect(page).toHaveURL(/\/settings\/storage$/);
  });

  test("a listener sees what they played on their own devices, names one, and none of the server's pages", async ({ page, browser, baseURL }) => {
    test.setTimeout(300_000); // deleting the account may wait for a backup
    await login(page);
    const admin = await headersFor(page);
    const album = await findAlbum(page.request, 1);
    test.skip(!album, "Needs an album. Set E2E_LIBRARY_PATH when running the setup project.");
    const [track] = (await body<{ items: { id: string; title: string; duration_ms: number }[] }>(await page.request.get(`/api/v1/tracks?album_id=${album!.id}&sort=title&limit=1`))).items;
    const username = unique("insights-w3");
    const password = "e2e insights passphrase";
    const person = (await body<{ id: string }>(await page.request.post("/api/v1/users", { data: { username, password, display_name: "Device listener", roles: ["user"] }, headers: admin }))).id;
    const context = await browser.newContext({ baseURL, viewport: { width: 1280, height: 900 } });
    try {
      const p = await context.newPage();
      await login(p, username, password);
      const headers = await headersFor(p);
      const device = await body<{ id: string }>(await p.request.post("/api/v1/devices", { data: { name: "Kitchen tablet", device_type: "tablet" }, headers }));
      const now = Date.now();
      for (const minutes of [60, 40]) {
        const sent = await body<{ counted: boolean }>(
          await p.request.post("/api/v1/playback/events", {
            data: { client_event_id: randomUUID(), track_id: track.id, device_id: device.id, started_at: new Date(now - minutes * 60_000).toISOString(), played_ms: track.duration_ms, final: true },
            headers,
          }),
        );
        expect(sent.counted).toBe(true);
      }

      await p.goto("/insights/devices?period=last_7");
      await settled(p, "insights-devices");
      const row = p.locator(`[data-testid=device-use][data-device-key="d:${device.id}"]`);
      await expect(row).toContainText("Kitchen tablet");
      await expect(row).toContainText("2 plays");

      // Renamed and grouped with the dialog of the settings; the focus comes back
      await row.getByRole("button", { name: "Edit Kitchen tablet" }).click();
      const dialog = p.getByRole("dialog", { name: "Edit device" });
      await dialog.getByLabel("Name").fill("Dining room");
      await dialog.getByLabel("Group").fill("Home");
      await dialog.getByRole("button", { name: "Save" }).click();
      await expect(dialog).toHaveCount(0);
      await expect(row).toContainText("Dining room");
      await expect(row).toContainText("in Home");
      await expect(row.getByRole("button", { name: "Edit Dining room" })).toBeFocused();

      // What is behind it: the track they played there, in the same period
      await row.getByRole("link", { name: "Dining room" }).click();
      await expect(p).toHaveURL(/\/insights\/devices\/details\?.*period=last_7/);
      await settled(p, "insights-details");
      await expect(p.getByTestId("details-tracks")).toContainText(track.title);

      // Nothing about the server: not listed, not opened, not answered
      await expect(p.getByRole("navigation", { name: "Insights", exact: true }).getByRole("link", { name: "Storage" })).toHaveCount(0);
      await p.goto("/insights/storage");
      await expect(p.getByText("You can’t open this page")).toBeVisible();
      for (const path of ["storage", "bandwidth", "costs", "server"]) expect((await p.request.get(`/api/v1/insights/${path}`)).status(), path).toBe(403);
    } finally {
      await context.close();
      const deleted = await deleteUserAccount(page.request, person, admin);
      expect(deleted.ok(), await deleted.text()).toBeTruthy();
    }
  });
});

// --- answered here ------------------------------------------------------------------------------------------------------------

/** What a server with two providers answered once (made-up data; the website's own tests draw the same). */
// eslint-disable-next-line @typescript-eslint/no-explicit-any -- an answer is changed here in ways its type doesn't allow
const answer = (key: string): any => (JSON.parse(readFileSync(join(test.info().project.testDir, "../src/lib/insights/w3/page-answers.json"), "utf8")) as Record<string, unknown>)[key];
const json = (route: Route, data: unknown, status = 200) => route.fulfill({ status, contentType: "application/json", body: JSON.stringify(data) });

test.describe("Insights: costs (answered here)", () => {
  test.beforeEach(async ({ page }) => login(page));
  test.afterEach(async ({ page }) => page.unrouteAll({ behavior: "ignoreErrors" }));

  test("estimated, projected, billed and reported stand beside each other and are never added up", async ({ page }) => {
    const costs = answer("/costs");
    const [first] = costs.accounts.data as { id: string; name: string; currency: string }[];
    const asked: string[] = [];
    await page.route(/\/api\/v1\/insights\/costs(\?|$)/, (route) => {
      asked.push(new URL(route.request().url()).search);
      return json(route, costs);
    });
    await page.route(/\/api\/v1\/insights\/extensions\/charges/, (route) =>
      json(route, { items: [{ module_id: "m", module_name: "Bill reader", key: "k", label: "November", provider: first.id, from: "2026-11-01", to: "2026-11-30", amount: 7.31, currency: "USD", final: false, computed_at: "2026-12-01T00:00:00Z" }] }),
    );
    await page.goto("/insights/costs?period=last_30&compare=previous");
    await settled(page, "insights-costs");
    expect(asked[0]).toContain("period=last_30");
    expect(asked[0]).toContain("compare=previous");

    // One number for each currency, and no sum of the two
    const numbers = page.getByTestId("costs-numbers");
    await expect(numbers).toContainText("Estimated cost in EUR");
    await expect(numbers).toContainText("Estimated cost in USD");
    await expect(numbers).toContainText("Amounts in different currencies are never added up.");
    await expect(page.getByTestId("costs-notice")).toContainText("It isn't the provider's bill");

    const account = page.getByTestId("costs-account").filter({ hasText: first.name });
    await expect(account).toContainText("Estimated");
    await expect(account).toContainText("Projected: if it goes on like this");
    await expect(account).toContainText("Not entered");
    await expect(account).toContainText("$7.31, reported by the module Bill reader, not final yet");

    // The currency is a choice in the address
    await page.getByTestId("costs-currency").getByRole("radio", { name: "USD" }).click();
    await expect(page).toHaveURL(/currency=USD/);
    await expect(page.getByRole("heading", { name: "Estimated cost over time, in USD" })).toBeVisible();
    await expect(page.getByTestId("costs-limits").getByRole("link", { name: "Change them in Cloud usage" })).toHaveAttribute("href", "/settings/storage/usage#usage-budget");
    expect(await violations(page)).toEqual([]);
  });

  test("a part that fails takes no other with it, and a page that fails is tried again", async ({ page }) => {
    const costs = answer("/costs");
    let state: "down" | "part" | "up" = "down";
    await page.route(/\/api\/v1\/insights\/costs(\?|$)/, (route) => {
      if (state === "down") return json(route, { error: { code: "internal_error", message: "Something went wrong.", details: null, request_id: "e2e" } }, 500);
      return json(route, state === "part" ? { ...costs, accounts: { status: "unavailable", message: "The database took too long.", as_of: null, data: null } } : costs);
    });
    await page.goto("/insights/costs");
    const shell = page.getByTestId("insights-shell");
    await expect(shell.getByRole("alert")).toContainText("Couldn’t load the costs", { timeout: 30_000 });
    state = "part";
    await shell.getByRole("alert").getByRole("button", { name: /try again/i }).click();
    await expect(page.getByTestId("costs-numbers")).toBeVisible();
    await expect(shell.getByRole("alert")).toContainText("The database took too long.");
    state = "up";
    await shell.getByRole("alert").getByRole("button", { name: /try again/i }).click();
    await expect(shell.getByRole("alert")).toHaveCount(0);
    await expect(page.getByTestId("costs-account").first()).toBeVisible();
  });
});
