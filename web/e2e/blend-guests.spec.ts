import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";
import { login, unique } from "./helpers";

/**
 * Phase 42 (Sonara Blend), guests without an account: a link opens on a page of its own, without a sign-in, the app around
 * it or the player; its token leaves the address at once and is never kept by the service worker or sent in an address; the
 * person joins after agreeing, enters music, comes back after a reload, and deletes everything. Passes axe, works at 360 px.
 * Guests are turned on for the server while the spec runs; everything it makes is deleted.
 */

const TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"];

async function headersFor(page: Page): Promise<Record<string, string>> {
  return { "X-CSRF-Token": (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "" };
}

async function axe(page: Page) {
  await page.waitForTimeout(300);
  const result = await new AxeBuilder({ page }).withTags(TAGS).analyze();
  expect(result.violations.filter((v) => v.impact === "serious" || v.impact === "critical").map((v) => `${v.id}: ${v.help}`)).toEqual([]);
}

async function fits(page: Page) {
  expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
}

test("a guest joins with a link, enters music, comes back and deletes everything", async ({ page, browser, baseURL }) => {
  await login(page);
  const headers = await headersFor(page);
  const name = unique("Garden party");
  const before = (await (await page.request.get("/api/v1/settings/blend")).json()) as { guests_enabled: boolean };
  const on = await page.request.put("/api/v1/settings/blend", { data: { ...before, guests_enabled: true }, headers });
  expect(on.ok(), await on.text()).toBeTruthy();
  const options = (await (await page.request.get("/api/v1/blends/options")).json()) as { switches: { id: string; default: boolean }[] };
  const choices = { sharing: Object.fromEntries(options.switches.map((s) => [s.id, s.default])), anonymous: false };
  const made = await page.request.post("/api/v1/blends", { data: { name, type: "group", choices, allow_guests: true }, headers });
  expect(made.ok(), await made.text()).toBeTruthy();
  const id = ((await made.json()) as { id: string }).id;
  const visitor = await browser.newContext({ baseURL, viewport: { width: 360, height: 800 } });
  try {
    const link = (await (await page.request.post(`/api/v1/blends/${id}/guests`, { data: { max_uses: 1 }, headers })).json()) as { path: string };
    const token = link.path.split("#")[1];
    const guest = await visitor.newPage();
    const asked: string[] = [];
    guest.on("request", (request) => asked.push(`${request.url()} ${request.headers().referer ?? ""}`));

    await guest.goto(link.path);
    await expect(guest.getByRole("heading", { level: 1, name })).toBeVisible();
    expect(new URL(guest.url()).hash).toBe("");
    await expect(guest.getByRole("navigation")).toHaveCount(0);
    await expect(guest.locator("audio")).toHaveCount(0);
    await fits(guest);
    await axe(guest);

    // by keyboard: nothing is stored without agreeing
    await guest.getByLabel("Your name").focus();
    await guest.keyboard.type("Gwen");
    await guest.keyboard.press("Enter");
    await expect(guest.getByText("Agree first. Nothing is stored unless you do.")).toBeVisible();
    await guest.getByRole("checkbox", { name: /I agree/ }).focus();
    await guest.keyboard.press("Space");
    await guest.getByRole("button", { name: "Join the Blend" }).focus();
    await guest.keyboard.press("Enter");
    await expect(guest.getByText(/You’re in as Gwen/)).toBeVisible();
    await expect(guest.getByRole("heading", { level: 1, name })).toBeFocused();

    await guest.getByLabel("Add an artist").fill("An artist nobody has");
    await guest.getByLabel("Add an artist").press("Enter");
    await guest.getByRole("group", { name: "Genres" }).getByRole("button", { name: "Jazz", exact: true }).click();
    await guest.getByRole("button", { name: "Save", exact: true }).click();
    await expect(guest.getByText("Saved. They count from the next playlist on.")).toBeVisible();
    await guest.getByLabel("Your list").fill("Somebody - A song\nSomebody else - Another song");
    await guest.getByRole("button", { name: "Use this list" }).click();
    await expect(guest.getByText("2 tracks read.")).toBeVisible();
    await fits(guest);
    await axe(guest);

    // a reload of the tab, and the link again although it was used up
    await guest.reload();
    await expect(guest.getByText(/You’re in as Gwen/)).toBeVisible();
    await guest.getByRole("tab", { name: "Your music" }).click();
    await expect(guest.getByRole("list", { name: "Your artists" })).toContainText("An artist nobody has");
    await guest.goto(link.path);
    await expect(guest.getByText(/You’re in as Gwen/)).toBeVisible();

    for (const tab of ["Playlist", "Votes", "Privacy"]) {
      await guest.getByRole("tab", { name: tab }).click();
      await expect(guest.getByRole("tabpanel", { name: tab })).toBeVisible();
      await fits(guest);
      await axe(guest);
    }

    // no token in an address or a referrer, nothing of the page in the service worker's caches
    expect(asked.filter((line) => line.includes(token) || line.includes("sbg_"))).toEqual([]);
    const kept = await guest.evaluate(async () => {
      const urls: string[] = [];
      for (const cache of await caches.keys()) for (const request of await (await caches.open(cache)).keys()) urls.push(request.url);
      return urls.filter((url) => url.includes("blend-guest"));
    });
    expect(kept).toEqual([]);
    // nothing of the app opens with a guest's access
    expect((await guest.request.get(`/api/v1/blends/${id}`)).status()).toBe(401);

    // the host sees them, marked as a guest. Whether they added music shows only once their name is beside what they rate
    // (off by default): their ratings wait for the next playlist, so the flag would change the moment they begin to count
    const listed = async () => ((await (await page.request.get(`/api/v1/blends/${id}/guests`)).json()) as { guests: { name: string; added_music: boolean | null }[] }).guests;
    expect(await listed()).toMatchObject([{ name: "Gwen (guest)", added_music: null }]);
    const privacy = guest.getByRole("tabpanel", { name: "Privacy" });
    await privacy.getByRole("switch", { name: "Show my name beside tracks" }).click();
    await privacy.getByRole("button", { name: "Save", exact: true }).click();
    await expect(privacy.getByText("Saved.", { exact: true })).toBeVisible();
    expect(await listed()).toMatchObject([{ name: "Gwen (guest)", added_music: true }]);

    await guest.getByRole("button", { name: "Leave and delete what I entered" }).click();
    await guest.getByRole("alertdialog").getByRole("button", { name: "Leave and delete" }).click();
    await expect(guest.getByTestId("guest-farewell")).toContainText(`You left “${name}”`);
    const left = (await (await page.request.get(`/api/v1/blends/${id}/guests`)).json()) as { guests: unknown[] };
    expect(left.guests).toEqual([]);
    await guest.reload();
    await expect(guest.getByText(/Open the link you were given/)).toBeVisible();
  } finally {
    await visitor.close();
    await page.request.delete(`/api/v1/blends/${id}`, { headers });
    await page.request.put("/api/v1/settings/blend", { data: before, headers });
  }
});
