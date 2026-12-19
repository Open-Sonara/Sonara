import { randomUUID } from "node:crypto";
import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Browser, type Page } from "@playwright/test";
import { deleteUserAccount, findAlbum, login, unique } from "./helpers";

/**
 * Phase 43 (Sonara Insights), cards and sharing: a card is made, downloaded, kept and deleted; a link opens for somebody
 * without an account on a page of its own, whose address loses the token at once and never sends it, and opens nothing once
 * it's stopped; what is shared with a person here is there for them until it's taken back; the public profile is looked at
 * before it's saved, and a private one closes its links; the explanations can be searched; plays are chosen and deleted, with
 * a new look at what goes when more came in meanwhile, and the analytics without the history. Every test makes people of its own
 * and deletes them at the end, and everything they made with them. Links are turned on for the server while a test needs
 * them, then put back.
 */

const TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"];
const PASSWORD = "e2e insights passphrase";
const DAY = 86_400_000;

async function headersFor(page: Page): Promise<Record<string, string>> {
  return { "X-CSRF-Token": (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "" };
}

async function axe(page: Page, selector = "body") {
  await page.waitForTimeout(300); // Radix animations
  const result = await new AxeBuilder({ page }).withTags(TAGS).include(selector).analyze();
  expect(result.violations.filter((v) => v.impact === "serious" || v.impact === "critical").map((v) => `${v.id}: ${v.help}`)).toEqual([]);
}

async function fits(page: Page) {
  expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth), "the page must not scroll sideways").toBeLessThanOrEqual(0);
}

interface Person {
  page: Page;
  name: string;
  username: string;
}

/**
 * People for one test, signed in, each in a browser of their own. `listened`: they played enough in the last days for others
 * to see a ranking (at least 20 plays; links leave out the last day). The accounts are deleted afterwards.
 */
async function withPeople(admin: Page, browser: Browser, baseURL: string | undefined, names: { name: string; listened: boolean }[], run: (people: Person[]) => Promise<void>) {
  const headers = await headersFor(admin);
  const album = await findAlbum(admin.request, 2);
  test.skip(!album, "Needs an album with two tracks. Set E2E_LIBRARY_PATH when running the setup project.");
  const tracks = ((await (await admin.request.get(`/api/v1/tracks?album_id=${album!.id}&sort=title&limit=2`)).json()) as { items: { id: string; duration_ms: number }[] }).items;
  const made: string[] = [];
  const people: Person[] = [];
  try {
    for (const { name, listened } of names) {
      const username = unique("insights");
      const account = await admin.request.post("/api/v1/users", { data: { username, password: PASSWORD, display_name: name, roles: ["user"] }, headers });
      expect(account.ok(), await account.text()).toBeTruthy();
      made.push(((await account.json()) as { id: string }).id);
      const page = await (await browser.newContext({ baseURL, viewport: { width: 1280, height: 900 }, acceptDownloads: true })).newPage();
      people.push({ page, name, username });
      await login(page, username, PASSWORD);
      if (!listened) continue;
      const events = Array.from({ length: 24 }, (_, i) => {
        const track = tracks[i % 3 === 0 ? 1 : 0];
        return { client_event_id: randomUUID(), track_id: track.id, started_at: new Date(Date.now() - (3 + (i % 6)) * DAY - i * 20 * 60_000).toISOString(), played_ms: track.duration_ms, final: true };
      });
      const sent = await page.request.post("/api/v1/playback/events/batch", { data: { events }, headers: await headersFor(page) });
      expect(sent.ok(), await sent.text()).toBeTruthy();
      expect(((await sent.json()) as { results: { counted: boolean }[] }).results.filter((r) => r.counted)).toHaveLength(24);
    }
    await run(people);
  } finally {
    for (const { page } of people) await page.context().close();
    for (const id of made) await deleteUserAccount(admin.request, id, headers);
  }
}

/** Links without an account are off until an administrator allows them. */
async function withLinks(admin: Page, run: () => Promise<void>) {
  const headers = await headersFor(admin);
  const before = (await (await admin.request.get("/api/v1/settings/insights")).json()) as { public_sharing: boolean };
  const save = async (public_sharing: boolean) => {
    const now = (await (await admin.request.get("/api/v1/settings/insights")).json()) as Record<string, unknown>;
    const saved = await admin.request.put("/api/v1/settings/insights", { data: { ...now, public_sharing }, headers });
    expect(saved.ok(), await saved.text()).toBeTruthy();
  };
  await save(true);
  try {
    await run();
  } finally {
    await save(before.public_sharing);
  }
}

/** The card maker with a card everybody in these tests can have: their most played songs of the last 30 days. */
async function makeCard(page: Page) {
  await page.goto("/insights/shared?make=top_tracks");
  await expect(page.getByTestId("insights-shared")).toBeVisible();
  await page.getByRole("combobox", { name: "Time", exact: true }).click();
  await page.getByRole("option", { name: "Last 30 days", exact: true }).click();
  await expect(page.getByTestId("card-picture").getByRole("img", { name: /^Top tracks, / })).toBeVisible({ timeout: 30_000 });
  await expect(page.getByTestId("card-download")).toBeEnabled();
}

interface Visit {
  page: Page;
  /** Every address this browser asked for, with what it said it came from. */
  asked: string[];
}

/** Somebody without an account, on a phone. */
async function visitor(browser: Browser, baseURL: string | undefined, run: (visit: Visit) => Promise<void>) {
  const context = await browser.newContext({ baseURL, viewport: { width: 360, height: 800 } });
  const page = await context.newPage();
  const asked: string[] = [];
  context.on("request", (request) => asked.push(`${request.url()} ${request.headers().referer ?? ""}`));
  try {
    await run({ page, asked });
  } finally {
    await context.close();
  }
}

/** Everything the browser keeps for this site. */
async function kept(page: Page): Promise<string> {
  return page.evaluate(async () => {
    const found: string[] = [JSON.stringify({ ...localStorage }), JSON.stringify({ ...sessionStorage }), document.cookie, JSON.stringify(history.state), document.documentElement.outerHTML];
    for (const name of await caches.keys()) {
      const cache = await caches.open(name);
      for (const request of await cache.keys()) found.push(request.url);
    }
    return found.join("\n");
  });
}

test.describe("Insights: cards and sharing", () => {
  test("a card is made, downloaded, kept and deleted", async ({ page, browser, baseURL }) => {
    test.setTimeout(300_000); // deleting an account may wait for a backup
    await login(page);
    await withPeople(page, browser, baseURL, [{ name: "Card Maker", listened: true }], async ([{ page: p }]) => {
      await makeCard(p);
      await axe(p, "[data-testid=insights-shell]");

      // what is on the picture is there as text too
      await p.getByTestId("card-picture").getByText("As text").click();
      await expect(p.getByTestId("card-text").getByRole("list", { name: "Top tracks" })).toBeVisible();

      const download = p.waitForEvent("download");
      await p.getByTestId("card-download").click();
      await p.getByRole("menuitem", { name: /^PNG/ }).click();
      expect((await download).suggestedFilename()).toMatch(/\.png$/);

      await p.getByTestId("card-keep").click();
      await expect(p.getByTestId("kept-card")).toHaveCount(1);
      await p.getByTestId("kept-card").click();
      await expect(p).toHaveURL(/card=/);
      await expect(p.getByTestId("kept-card-view").getByRole("heading", { level: 3 })).toBeFocused();
      await p.setViewportSize({ width: 360, height: 740 });
      await fits(p);
      await axe(p, "[data-testid=insights-shell]");
      await p.getByTestId("kept-card-delete").click();
      await p.getByRole("alertdialog").or(p.getByRole("dialog")).getByRole("button", { name: "Delete", exact: true }).click();
      await expect(p).not.toHaveURL(/card=/);
      await expect(p.getByRole("heading", { level: 3, name: "What it says" })).toBeVisible();
      await expect(p.getByTestId("kept-card")).toHaveCount(0);
      await fits(p);
    });
  });

  test("a link opens without an account, keeps its token out of every address, and opens nothing once it's stopped", async ({ page, browser, baseURL }) => {
    test.setTimeout(300_000);
    await login(page);
    await withLinks(page, () =>
      withPeople(page, browser, baseURL, [{ name: "Link Maker", listened: true }], async ([{ page: p, username }]) => {
        await makeCard(p);
        await p.getByTestId("insights-share").click();
        const dialog = p.getByTestId("insights-share-dialog");
        await dialog.getByTestId("share-link-tab").click();
        await expect(dialog.getByTestId("share-preview").getByRole("img", { name: /^Top tracks, / })).toBeVisible({ timeout: 30_000 });
        await axe(p, "[data-testid=insights-share-dialog]");
        await dialog.getByRole("textbox", { name: "Name for your list" }).fill("For the forum");
        await dialog.getByTestId("share-link-submit").click();
        const address = await dialog.getByTestId("share-link-address").inputValue();
        const [path, token] = [new URL(address).pathname, new URL(address).hash.slice(1)];
        expect(path).toBe("/shared");
        expect(token.length).toBeGreaterThan(20);
        await dialog.getByRole("button", { name: "Done" }).click();
        await expect(dialog).toHaveCount(0);
        await expect(p.getByTestId("insights-share")).toBeFocused();

        await visitor(browser, baseURL, async ({ page: guest, asked }) => {
          await guest.goto(address);
          await expect(guest.getByRole("heading", { level: 1 })).toBeVisible();
          await expect(guest.getByRole("img", { name: /^Top tracks, / })).toBeVisible();
          // Its own page: no way into the app, no player, nothing about who made it.
          await expect(guest.getByRole("navigation")).toHaveCount(0);
          await expect(guest.getByRole("link")).toHaveCount(0);
          await expect(guest.locator("audio")).toHaveCount(0);
          await expect(guest.getByTestId("shared-link")).not.toContainText("Link Maker");
          await expect(guest.getByTestId("shared-link")).not.toContainText(username);
          await fits(guest);
          await axe(guest);
          // The token is in no address, in nothing the browser keeps, and nowhere on the page.
          expect(guest.url()).toBe(`${new URL(address).origin}/shared`);
          expect(asked.some((a) => a.includes("/api/v1/public/insights/link"))).toBe(true);
          expect(asked.filter((a) => a.includes(token))).toEqual([]);
          expect(await kept(guest)).not.toContain(token);
          expect(await guest.context().cookies()).toEqual([]);

          // Loading the page again needs the link again, and going back doesn't bring the token back.
          await guest.reload();
          await expect(guest.getByTestId("shared-link-none")).toBeVisible();
          await guest.goto("/login");
          await guest.goBack();
          await expect(guest.getByTestId("shared-link")).toBeVisible();
          expect(guest.url()).not.toContain(token);
        });

        // In the browser of somebody who is signed in, where the app's service worker runs: the same page, asked without the session.
        const own = await p.context().newPage();
        const question = own.waitForRequest((request) => request.url().endsWith("/api/v1/public/insights/link"));
        await own.goto(address);
        await expect(own.getByRole("img", { name: /^Top tracks, / })).toBeVisible();
        await expect(own.getByRole("navigation")).toHaveCount(0);
        expect((await (await question).allHeaders()).cookie).toBeUndefined();
        expect(await kept(own)).not.toContain(token);
        await own.close();

        await p.goto("/insights/shared?view=sharing");
        const row = p.getByTestId("link-row").filter({ hasText: "For the forum" });
        await expect(row).toContainText("opened");
        await row.getByTestId("stop-sharing").click();
        await p.getByRole("alertdialog").or(p.getByRole("dialog")).getByRole("button", { name: "Stop sharing", exact: true }).click();
        await expect(row).toHaveAttribute("data-state", "revoked");
        await axe(p, "[data-testid=insights-shell]");

        // Ended, or never there: one and the same answer.
        for (const one of [address, `${address.split("#")[0]}#${"x".repeat(token.length)}`]) {
          await visitor(browser, baseURL, async ({ page: guest, asked }) => {
            await guest.goto(one);
            const said = guest.getByTestId("shared-link-ended");
            await expect(said).toBeVisible();
            expect((await said.innerText()).replace(/\s+/g, " ")).toBe("This link doesn’t work It may have ended, or it isn’t complete. Ask whoever gave it to you.");
            await expect(guest.getByTestId("shared-link").getByRole("button")).toHaveCount(0);
            expect(asked.filter((a) => a.includes(one.split("#")[1]))).toEqual([]);
            await axe(guest);
          });
        }

        await row.getByTestId("stop-sharing").click(); // takes it off the list
        await expect(p.getByText("You have no links.")).toBeVisible();
      }),
    );
  });

  test("what is shared with somebody here is there for them until it's taken back", async ({ page, browser, baseURL }) => {
    test.setTimeout(420_000);
    await login(page);
    const reader = unique("Reader");
    const people = [
      { name: "Sharer", listened: true },
      { name: reader, listened: false },
    ];
    await withPeople(page, browser, baseURL, people, async ([{ page: p }, { page: other, username }]) => {
      await makeCard(p);
      await p.getByTestId("insights-share").click();
      const dialog = p.getByTestId("insights-share-dialog");
      await expect(dialog.getByTestId("share-preview").getByRole("img", { name: /^Top tracks, / })).toBeVisible({ timeout: 30_000 });
      await dialog.getByTestId("share-submit").click();
      await expect(dialog.getByText("Choose with whom.")).toBeVisible();
      await dialog.getByTestId("share-search").fill(reader);
      await dialog.getByTestId("share-person").filter({ hasText: `@${username}` }).click();
      await dialog.getByRole("textbox", { name: "Title they see" }).fill("What I played");
      await axe(p, "[data-testid=insights-share-dialog]");
      await dialog.getByTestId("share-submit").click();
      await expect(dialog).toHaveCount(0);

      await other.goto("/insights/shared?view=with-me");
      await other.getByTestId("shared-with-me").getByRole("link", { name: /What I played/ }).click();
      await expect(other.getByRole("heading", { level: 3, name: "What I played" })).toBeFocused();
      await expect(other.getByTestId("opened-share")).toContainText("Card from Sharer");
      await expect(other.getByTestId("opened-share").getByRole("img", { name: /^Top tracks, / })).toBeVisible();
      await other.setViewportSize({ width: 360, height: 740 });
      await fits(other);
      await axe(other, "[data-testid=insights-shell]");

      await p.goto("/insights/shared?view=sharing");
      const row = p.getByTestId("share-row").filter({ hasText: "What I played" });
      await expect(row).toContainText(reader);
      await row.getByTestId("stop-sharing").click();
      await p.getByRole("alertdialog").or(p.getByRole("dialog")).getByRole("button", { name: "Stop sharing", exact: true }).click();
      await expect(row).not.toHaveAttribute("data-state", "active");

      await other.reload();
      await expect(other.getByText("This isn’t shared with you any more")).toBeVisible();
      await expect(other.getByTestId("opened-share")).toHaveCount(0);
      await other.goto("/insights/shared?view=with-me");
      await expect(other.getByText("Nothing is shared with you")).toBeVisible();
    });
  });

  test("the public profile is looked at before it's saved, opens with a link, and a private one opens nothing", async ({ page, browser, baseURL }) => {
    test.setTimeout(300_000);
    await login(page);
    await withLinks(page, () =>
      withPeople(page, browser, baseURL, [{ name: "Profile Owner", listened: true }], async ([{ page: p }]) => {
        await p.goto("/insights/shared?view=profile");
        const form = p.getByTestId("profile-form");
        await expect(form.getByRole("radio", { name: "Private", exact: true })).toBeChecked();
        await expect(p.getByText("Nothing is on the page. Turn a statistic on to see it here.")).toBeVisible();
        await form.getByTestId("profile-statistic-top_tracks").getByRole("switch").click();
        await expect(p.getByTestId("profile-preview").getByRole("heading", { level: 3 })).toHaveCount(1, { timeout: 30_000 });
        await form.getByRole("switch", { name: "Show my name" }).click();
        await expect(p.getByTestId("profile-preview")).toContainText("Profile Owner", { timeout: 30_000 });
        await expect(p.getByTestId("profile-where")).toHaveCount(0); // not saved: nobody can see it
        await axe(p, "[data-testid=insights-shell]");

        await form.getByRole("radio", { name: "Only with a link", exact: true }).click();
        await p.getByTestId("profile-save").click();
        await expect(p.getByTestId("profile-save")).toBeDisabled();
        await p.getByTestId("profile-link").click();
        await p.getByTestId("profile-link-submit").click();
        const address = await p.getByTestId("share-link-address").inputValue();
        await p.getByTestId("profile-link-dialog").getByRole("button", { name: "Done" }).click();

        await visitor(browser, baseURL, async ({ page: guest }) => {
          await guest.goto(address);
          await expect(guest.getByRole("heading", { level: 1, name: "Listening statistics" })).toBeVisible();
          await expect(guest.getByTestId("shared-link")).toContainText("Profile Owner");
          await expect(guest.getByTestId("profile-top_tracks")).toBeVisible();
          await fits(guest);
          await axe(guest);
        });

        await form.getByRole("radio", { name: "Private", exact: true }).click();
        await p.getByTestId("profile-save").click();
        await expect(p.getByTestId("profile-where")).toHaveCount(0);
        await visitor(browser, baseURL, async ({ page: guest }) => {
          await guest.goto(address);
          await expect(guest.getByTestId("shared-link-ended")).toBeVisible();
        });
        await p.setViewportSize({ width: 360, height: 740 });
        await fits(p);
      }),
    );
  });

  test("chosen plays are deleted after a look at what goes, and the analytics without the history", async ({ page, browser, baseURL }) => {
    test.setTimeout(300_000); // deleting an account may wait for a backup
    await login(page);
    await withPeople(page, browser, baseURL, [{ name: "Robin", listened: true }], async ([robin]) => {
      const me = robin.page;
      const history = async () => ((await (await me.request.get("/api/v1/me/history/preview")).json()) as { events: number }).events;
      const top = (await (await me.request.get("/api/v1/me/history?limit=100")).json()) as { items: { track: { id: string; title: string; duration_ms: number } | null }[] };
      const counts = new Map<string, number>();
      for (const { track } of top.items) if (track) counts.set(track.id, (counts.get(track.id) ?? 0) + 1);
      const song = top.items.find(({ track }) => track && counts.get(track.id) === 8)!.track!;

      await me.setViewportSize({ width: 360, height: 800 });
      await me.goto(`/settings/privacy?track=${song.id}#choose-plays`);
      const choose = me.getByRole("region", { name: "Choose plays to delete" });
      await expect(choose.getByRole("list", { name: "Songs: chosen" })).toContainText(song.title);
      await expect(choose.getByTestId("deletion-preview")).toContainText("8 plays would go");
      await expect(choose.getByTestId("what-stays")).toBeVisible();
      await fits(me);
      await axe(me);

      // One more came in since the number was shown: nothing goes before the new number was seen.
      const event = { client_event_id: randomUUID(), track_id: song.id, started_at: new Date(Date.now() - 2 * DAY).toISOString(), played_ms: song.duration_ms, final: true };
      await choose.getByTestId("delete-chosen").click();
      await expect(me.getByRole("alertdialog", { name: "Delete 8 plays?" })).toContainText("This can’t be undone.");
      expect((await me.request.post("/api/v1/playback/events/batch", { data: { events: [event] }, headers: await headersFor(me) })).ok()).toBeTruthy();
      await me.getByRole("button", { name: "Delete 8 plays" }).click();
      const again = me.getByRole("alertdialog", { name: "Delete 9 plays?" });
      await expect(again.getByRole("alert")).toContainText("There are more plays now than you were shown.");
      expect(await history()).toBe(25);
      await axe(me, "[role=alertdialog]");
      await again.getByRole("button", { name: "Delete 9 plays" }).click();
      await expect(choose.getByTestId("deletion-outcome")).toContainText("9 plays deleted.");
      await expect(choose.getByTestId("deletion-outcome")).toBeFocused();
      expect(await history()).toBe(16);

      // What was counted from the plays goes, the plays stay.
      await me.getByTestId("delete-analytics").click();
      const analytics = me.getByRole("alertdialog", { name: "Delete all your analytics?" });
      await expect(analytics.getByTestId("what-stays")).toBeVisible();
      await axe(me, "[role=alertdialog]");
      await analytics.getByRole("button", { name: "Delete all my analytics" }).click();
      await expect(analytics).toBeHidden();
      await expect(me.getByTestId("delete-analytics")).toBeFocused();
      expect(await history()).toBe(16);
    });
  });

  test("the explanations can be searched, and scrobbling says how plays come back from other services", async ({ page }) => {
    await login(page);
    await page.goto("/insights/settings");
    await page.getByTestId("insights-how").click();
    const drawer = page.getByTestId("insights-methodology");
    await expect(drawer.locator("[data-testid^=definition-]").first()).toBeVisible();
    const all = await drawer.locator("[data-testid^=definition-]").count();
    await drawer.getByRole("searchbox", { name: "Find a word or a number" }).fill("skip");
    await expect.poll(() => drawer.locator("[data-testid^=definition-]").count()).toBeLessThan(all);
    await expect(drawer.locator("[data-testid^=definition-]").first()).toBeVisible();
    await axe(page, "[data-testid=insights-methodology]");
    await page.keyboard.press("Escape");
    await expect(drawer).toHaveCount(0);

    await page.goto("/settings/integrations/scrobbling");
    await expect(page.getByTestId("scrobble-incoming")).toBeVisible();
    await expect(page.getByTestId("scrobble-incoming").getByRole("link").first()).toBeVisible();
    await page.setViewportSize({ width: 360, height: 740 });
    await fits(page);
    await axe(page, "[data-testid=scrobble-incoming]");
  });
});
