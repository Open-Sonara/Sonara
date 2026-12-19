import { randomUUID } from "node:crypto";
import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Browser, type Page } from "@playwright/test";
import { deleteUserAccount, findAlbum, login, signOut, unique } from "./helpers";

/**
 * Phase 43 (Sonara Insights), the pages about listening. A listener is made for each test with plays at known times: 24 in the
 * last days (three sessions of eight), eight the week before. The overview has Statistics' place and counts exactly these;
 * listening shows when, and leads to the sessions; the history finds a play; two periods stand side by side and print; every
 * page fits a phone and passes axe in light and dark; what was looked at stays readable without a connection, says from when
 * it is, and goes with the session. Whoever has no history yet is led on. The accounts are deleted at the end.
 */

const TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"];
const DAY = 86_400_000;

interface Track {
  id: string;
  title: string;
  duration_ms: number;
}

async function headersFor(page: Page): Promise<Record<string, string>> {
  return { "X-CSRF-Token": (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "" };
}

async function axe(page: Page, where: string) {
  await page.waitForTimeout(300); // Radix animations
  const result = await new AxeBuilder({ page }).withTags(TAGS).include("[data-testid=insights-shell]").analyze();
  expect(
    result.violations.filter((v) => v.impact === "serious" || v.impact === "critical").map((v) => `${v.id}: ${v.nodes.slice(0, 3).map((n) => n.target.join(" ")).join(" | ")}`),
    where,
  ).toEqual([]);
}

async function fits(page: Page, where: string) {
  const [content, window] = await page.evaluate(() => [document.documentElement.scrollWidth, document.documentElement.clientWidth]);
  expect(content, `${where} must not scroll sideways`).toBeLessThanOrEqual(window);
}

/** A listener of their own in a browser of their own; `listened`: with the plays described above. */
async function withListener(admin: Page, browser: Browser, baseURL: string | undefined, listened: boolean, run: (page: Page, tracks: Track[]) => Promise<void>) {
  await login(admin);
  const headers = await headersFor(admin);
  const album = await findAlbum(admin.request, 2);
  test.skip(!album, "Needs an album with two tracks. Set E2E_LIBRARY_PATH when running the setup project.");
  const tracks = ((await (await admin.request.get(`/api/v1/tracks?album_id=${album!.id}&sort=title&limit=2`)).json()) as { items: Track[] }).items;
  const username = unique("listening");
  const password = "e2e listening passphrase";
  const made = await admin.request.post("/api/v1/users", { data: { username, password, display_name: "E2E Listener", roles: ["user"] }, headers });
  expect(made.ok(), await made.text()).toBeTruthy();
  const { id } = (await made.json()) as { id: string };
  const context = await browser.newContext({ baseURL, viewport: { width: 1280, height: 900 } });
  try {
    const page = await context.newPage();
    await login(page, username, password);
    if (listened) {
      // Eight plays, five minutes apart, on each of these days; of three plays in a row the third is the other song.
      const events = [1, 2, 3, 9].flatMap((day) =>
        Array.from({ length: 8 }, (_, i) => {
          const track = tracks[i % 3 === 2 ? 1 : 0];
          return { client_event_id: randomUUID(), track_id: track.id, started_at: new Date(Date.now() - day * DAY - i * 5 * 60_000).toISOString(), played_ms: track.duration_ms, final: true };
        }),
      );
      const sent = await page.request.post("/api/v1/playback/events/batch", { data: { events }, headers: await headersFor(page) });
      expect(sent.ok(), await sent.text()).toBeTruthy();
      expect(((await sent.json()) as { results: { counted: boolean }[] }).results.filter((r) => r.counted)).toHaveLength(32);
    }
    await run(page, tracks);
  } finally {
    await context.setOffline(false);
    await context.close();
    await deleteUserAccount(admin.request, id, headers);
  }
}

const plays = (page: Page) => page.getByTestId("insights-total-plays").locator("dd").first();

test.describe("Insights: listening", () => {
  test("the overview has Statistics' place, and its numbers lead to when, to the sessions and to each play", async ({ page, browser, baseURL }) => {
    test.setTimeout(300_000); // deleting an account may wait for a backup
    await withListener(page, browser, baseURL, true, async (p, tracks) => {
      // An old address keeps its period.
      await p.goto("/stats?period=7d");
      await expect(p).toHaveURL(/\/insights\?period=last_7$/);
      await expect(plays(p)).toHaveText("24");
      await expect(p.getByTestId("insights-over-time")).toBeVisible();
      await expect(p.getByTestId("top-tracks").getByTestId("track-row")).toHaveCount(2);
      await expect(p.getByTestId("top-tracks").getByTestId("track-row").first()).toContainText(tracks[0].title);
      await expect(p.getByTestId("figure-sessions")).toContainText("3");

      // When: the heatmap, also as a table, and another one that stays in the address.
      await p.getByRole("navigation", { name: "Insights" }).getByRole("link", { name: "Listening" }).last().click();
      await expect(p).toHaveURL(/\/insights\/listening\?.*period=last_7/);
      const heatmap = p.getByTestId("insights-heatmap");
      await expect(heatmap).toBeVisible();
      await p.getByRole("combobox", { name: "Heatmap" }).click();
      await p.getByRole("option", { name: "Weekdays", exact: true }).click();
      await expect(p).toHaveURL(/heatmap=weekday/);
      await p.reload();
      await expect(p.getByRole("combobox", { name: "Heatmap" })).toContainText("Weekdays");

      // The sessions, the last one first, and what was played in it.
      // The page's last parts are asked for when somebody comes near them.
      await expect
        .poll(async () => {
          await p.evaluate(() => document.querySelector("#main")?.scrollTo(0, 1_000_000));
          return p.getByTestId("insights-sessions").count();
        })
        .toBe(1);
      await p.getByTestId("insights-sessions").getByRole("link", { name: "All sessions" }).click();
      await expect(p.getByTestId("session-list").getByRole("listitem")).toHaveCount(3);
      await p.getByTestId("session-list").getByRole("listitem").first().getByRole("link").first().click();
      await expect(p.getByTestId("session-figures")).toContainText("8");
      await expect(p.getByTestId("session-plays").getByTestId("play-row")).toHaveCount(8);

      // The history: every play, found by its name, with what is known of it.
      await p.goto("/insights/history?period=last_7");
      await expect(p.getByTestId("history-list").getByTestId("play-row")).toHaveCount(24);
      await expect(p.getByTestId("history-totals")).toContainText("24 plays");
      await p.getByTestId("insights-shell").getByRole("searchbox").fill(tracks[1].title);
      await expect(p).toHaveURL(/[?&]q=/);
      await expect(p.getByTestId("history-totals")).toContainText(tracks[1].title);
      const row = p.getByTestId("history-list").getByTestId("play-row").first();
      await expect(row).toContainText(tracks[1].title);
      await row.getByRole("button", { name: /^Details of/ }).click();
      await expect(row.getByTestId("play-details")).toBeVisible();

      // One play goes, after what goes with it was said.
      await row.getByTestId("play-remove").click();
      await expect(p.getByTestId("remove-play-preview")).toBeVisible();
      await p.getByTestId("remove-play-confirm").click();
      await expect(p.getByTestId("remove-play")).toHaveCount(0);
      await p.goto("/insights/history?period=last_7");
      await expect(p.getByTestId("history-totals")).toContainText("23 plays");
    });
  });

  test("two periods stand side by side: amounts, no percentages from too few plays, and a page that prints", async ({ page, browser, baseURL }) => {
    test.setTimeout(300_000);
    await withListener(page, browser, baseURL, true, async (p) => {
      await p.goto("/insights?period=last_7");
      await p.getByRole("link", { name: "Compare periods" }).click();
      await expect(p).toHaveURL(/\/insights\/compare\?.*period=last_7/);
      await expect(p.getByTestId("compare-lead")).toContainText(/more than|about as much as/);
      const numbers = p.getByTestId("compare-numbers");
      const row = numbers.getByRole("row", { name: /^Plays/ });
      await expect(row.getByRole("cell").nth(0)).toHaveText("24");
      await expect(row.getByRole("cell").nth(1)).toContainText("8");
      await expect(row.getByRole("cell").last()).toHaveText("+16");
      await expect(p.getByText(/There are no percentages where a period has fewer than 20 plays/)).toBeVisible();
      await expect(p.getByTestId("compare-top-artist")).toBeVisible();

      // What is behind a number, and back to it.
      const behind = row.getByRole("button", { name: /^Plays, .*: 24\. Show what is behind it$/ });
      await behind.click();
      await expect(p.getByRole("dialog")).toBeVisible();
      await p.keyboard.press("Escape");
      await expect(behind).toBeFocused();

      // A third period, in the address; it can be taken out again.
      await p.getByRole("button", { name: "Add a period" }).click();
      await expect(p).toHaveURL(/with=/);
      await expect(numbers.getByRole("columnheader")).toHaveCount(4);
      await p.getByRole("button", { name: "Take out the third period" }).click();
      await expect(numbers.getByRole("columnheader")).toHaveCount(4); // two periods, and the change

      // On paper: the comparison only, with whole lists.
      await p.emulateMedia({ media: "print" });
      await expect(numbers).toBeVisible();
      await expect(p.getByTestId("compare-periods")).toBeHidden();
      await expect(p.getByTestId("user-menu-trigger")).toBeHidden();
      await p.emulateMedia({ media: "screen" });
    });
  });

  test("every page fits a phone and passes axe in light and dark", async ({ page, browser, baseURL }) => {
    test.setTimeout(300_000);
    await withListener(page, browser, baseURL, true, async (p) => {
      const sessions = (await (await p.request.get("/api/v1/insights/sessions?period=last_30")).json()) as { items: { id: string }[] };
      const pages: [string, string][] = [
        ["/insights?period=last_30&compare=previous", "insights-lead"],
        ["/insights/listening?period=last_30", "insights-heatmap"],
        ["/insights/listening/sessions?period=last_30", "session-list"],
        [`/insights/listening/sessions/${sessions.items[0].id}`, "session-plays"],
        ["/insights/history?period=last_30", "history-list"],
        ["/insights/compare?period=last_7", "compare-numbers"],
      ];
      for (const theme of ["light", "dark"] as const) {
        const saved = await p.request.put("/api/v1/me/preferences", { data: { theme }, headers: await headersFor(p) });
        expect(saved.ok(), await saved.text()).toBeTruthy();
        await p.setViewportSize(theme === "dark" ? { width: 360, height: 800 } : { width: 1280, height: 900 });
        for (const [path, testId] of pages) {
          await p.goto(path);
          await expect(p.getByTestId(testId)).toBeVisible({ timeout: 30_000 });
          await expect(p.getByTestId("insights-shell").getByRole("alert")).toHaveCount(0);
          await fits(p, path);
          await axe(p, `${path} in ${theme}`);
        }
      }
    });
  });

  test("what was looked at stays readable without a connection, says from when it is, and goes with the session", async ({ page, browser, baseURL }) => {
    test.setTimeout(300_000);
    await withListener(page, browser, baseURL, true, async (p) => {
      await p.goto("/insights?period=last_7");
      await expect(plays(p)).toHaveText("24");
      // Opened before, with the service worker in place: the page itself can be had again.
      await p.evaluate(() => navigator.serviceWorker.ready.then(() => true));
      await p.reload();
      await expect(plays(p)).toHaveText("24");
      await expect(p.getByTestId("insights-from")).toHaveCount(0);
      const kept = () =>
        p.evaluate(
          () =>
            new Promise<string[]>((resolve, reject) => {
              const open = indexedDB.open("sonara-insights", 1);
              open.onupgradeneeded = () => open.result.createObjectStore("answers", { keyPath: "id" }).createIndex("at", "at");
              open.onerror = () => reject(open.error);
              open.onsuccess = () => {
                const all = open.result.transaction("answers").objectStore("answers").getAllKeys();
                all.onsuccess = () => {
                  open.result.close();
                  resolve(all.result.map(String));
                };
              };
            }),
        );
      await expect.poll(async () => (await kept()).some((key) => key.includes('"overview"'))).toBe(true);

      // The connection goes: the numbers stay, with their time.
      await p.context().setOffline(true);
      await expect(p.getByTestId("insights-from")).toContainText(/You’re offline\. These numbers are from .+\./);
      await expect(plays(p)).toHaveText("24");

      // Sonara opened without one: the last numbers, to read.
      await p.reload();
      await expect(p.getByTestId("last-numbers")).toContainText(/These numbers are from .+; what you played since isn’t in them/);
      await expect(p.getByTestId("last-numbers")).toContainText("24");

      // With a connection again they are today's.
      await p.context().setOffline(false);
      await p.getByRole("button", { name: "Try to reconnect" }).click();
      await p.goto("/insights?period=last_7");
      await expect(plays(p)).toHaveText("24");
      await expect(p.getByTestId("insights-from")).toHaveCount(0);

      // Signing out leaves none of it on the device.
      await signOut(p);
      await expect.poll(kept).toEqual([]);
    });
  });

  test("without a history every page leads somewhere", async ({ page, browser, baseURL }) => {
    test.setTimeout(300_000);
    await withListener(page, browser, baseURL, false, async (p) => {
      for (const path of ["/insights", "/insights/listening", "/insights/listening/sessions", "/insights/history", "/insights/compare"]) {
        await p.goto(path);
        await expect(p.getByText("Nothing played yet")).toBeVisible();
        await fits(p, path);
      }
    });
  });
});
