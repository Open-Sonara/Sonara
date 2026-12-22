import { expect, test, type Page } from "@playwright/test";
import { login, unique } from "./helpers";

/**
 * Phase 44 (Sonara Visualizer), U5: other screens, overlays, lights and the visualizer beside the rest of Sonara.
 * A display opened in the same browser follows the player, says so, is listed and ended; an overlay is made, its page opens
 * from its secret address (which leaves the address bar at once), and it's deleted; adding a light warns about a token over
 * http and offers pairing for a bridge; a playlist gets a picture of its own and loses it again; a Blend shares a look with
 * everybody in it, and its owner turns it off for themselves. What the spec makes is
 * deleted again. With E2E_LIGHT_STANDINS=1 (a stack whose lights are led to the stand-ins of server/tests/lights_fakes.py,
 * WLED at 192.168.7.10) a light is also added, checked and tested.
 */

const API = "/api/v1/visualizer";

async function headers(page: Page) {
  return { "X-CSRF-Token": (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "" };
}
async function call(page: Page, method: "patch" | "delete" | "post" | "put", url: string, data?: object) {
  const answer = await page.request[method](url, { ...(data ? { data } : {}), headers: await headers(page) });
  expect(answer.ok(), `${method} ${url}: ${answer.status()}`).toBe(true);
  return answer;
}

test.beforeEach(async ({ page }) => {
  await login(page);
  await call(page, "patch", `${API}/settings`, { enabled: true, privacy: { displays: true, overlays: true } });
});

test("a display in the same browser: it follows, says how, is listed, and is ended from the page", async ({ page, context }) => {
  test.setTimeout(90_000);
  const display = await context.newPage();
  const response = await display.goto("/visualizer-display");
  expect(response?.headers()["referrer-policy"]).toBe("no-referrer");
  await expect(display.getByRole("heading", { level: 1, name: "Visualizer on this screen" })).toBeAttached();
  // Its status in words (nothing plays in a test: waiting for music, or the picture without the music).
  await expect(display.getByTestId("display-status")).toBeVisible();
  await display.getByRole("button", { name: "Settings" }).click();
  const sheet = display.getByRole("dialog", { name: "This display" });
  await expect(sheet).toBeVisible();
  await display.keyboard.press("Escape");
  await expect(sheet).toBeHidden();

  await page.goto("/visualizer/displays");
  await expect(page.getByRole("heading", { level: 2, name: "Connected now" })).toBeVisible();
  const row = page.locator('[data-testid="companion"][data-role="display"]').first();
  await expect(row).toBeVisible({ timeout: 20_000 });
  await row.getByRole("button", { name: "End" }).click();
  await page.getByRole("alertdialog").getByRole("button", { name: "End it" }).click();
  await expect(display.getByText(/ended|was ended|Connect again/i).first()).toBeVisible({ timeout: 20_000 });
  await display.close();
});

test("an overlay: made, opened from its secret address that leaves the address bar, and deleted", async ({ page, browser, baseURL }) => {
  test.setTimeout(90_000);
  const name = unique("Stream overlay");
  await page.goto("/visualizer/displays");
  await page.getByRole("button", { name: "New overlay" }).click();
  await expect(page).toHaveURL(/\/visualizer\/displays\/overlays\/[0-9a-f-]{36}$/);
  const id = page.url().split("/").pop()!;
  try {
    await expect(page.getByTestId("overlay-preview")).toBeVisible();
    await page.getByRole("textbox", { name: "Name" }).fill(name);
    await page.getByRole("button", { name: "Save" }).click();
    await expect(page.getByRole("heading", { level: 2, name: new RegExp(name) })).toBeVisible();
    await expect(page.getByTestId("overlay-address")).toContainText("#viz_");
    await expect(page.getByTestId("overlay-address")).not.toContainText(/#viz_[A-Za-z0-9_-]{16}/); // shown masked

    // The page streaming software opens: signed out, no cookies, and the secret leaves the address bar.
    const overlay = (await (await page.request.get(`${API}/overlays/${id}`)).json()) as { path: string };
    const obs = await browser.newContext({ baseURL });
    const tab = await obs.newPage();
    const asked: string[] = [];
    tab.on("request", (r) => asked.push(r.url()));
    const answer = await tab.goto(overlay.path);
    expect(answer?.headers()["referrer-policy"]).toBe("no-referrer");
    await expect(tab.getByRole("heading", { level: 1 })).toBeAttached();
    await expect.poll(() => tab.url()).not.toContain("#viz_");
    const secret = overlay.path.split("#")[1];
    expect(asked.filter((u) => u.includes(secret))).toEqual([]);
    await obs.close();

    await page.getByRole("button", { name: "Delete overlay" }).click();
    await page.getByRole("alertdialog").getByRole("button", { name: /Delete/ }).click();
    await expect(page).toHaveURL(/\/visualizer\/displays$/);
  } finally {
    await page.request.delete(`${API}/overlays/${id}`, { headers: await headers(page) });
  }
});

test("adding a light: a token over http is called unencrypted, a bridge is paired", async ({ page }) => {
  await page.goto("/visualizer/lights/devices/new");
  await expect(page.getByRole("heading", { level: 2, name: "Add a light" })).toBeVisible();
  await page.getByRole("radio", { name: /Home Assistant/ }).check();
  await page.getByRole("textbox", { name: "Address" }).fill("http://192.168.7.11:8123");
  await expect(page.getByText(/token travels unencrypted/)).toBeVisible();
  await page.getByRole("textbox", { name: "Address" }).fill("https://192.168.7.11:8123");
  await expect(page.getByText(/token travels unencrypted/)).toBeHidden();
  await page.getByRole("radio", { name: /Hue/ }).check();
  await expect(page.getByRole("button", { name: "Pair" })).toBeDisabled();
  await page.getByRole("textbox", { name: "Address" }).fill("192.168.7.12");
  await expect(page.getByRole("button", { name: "Pair" })).toBeEnabled();
});

test("a WLED strip at a stand-in: added, checked, tested and removed", async ({ page }) => {
  test.skip(process.env.E2E_LIGHT_STANDINS !== "1", "needs a stack whose lights are led to the stand-ins");
  test.setTimeout(90_000);
  await call(page, "put", "/api/v1/settings/visualizer", { ...(await (await page.request.get("/api/v1/settings/visualizer")).json()).values, lights_enabled: true });
  const name = unique("Shelf strip");
  await page.goto("/visualizer/lights/devices/new");
  await page.getByRole("textbox", { name: "Address" }).fill("192.168.7.10");
  await page.getByRole("button", { name: "Look at it" }).click();
  await expect(page.getByTestId("light-found")).toBeVisible({ timeout: 20_000 });
  await page.getByRole("textbox", { name: "Name" }).first().fill(name);
  await page.getByRole("button", { name: "Add the light" }).click();
  await expect(page).toHaveURL(/\/visualizer\/lights\/devices\/[0-9a-f-]{36}$/);
  const id = page.url().split("/").pop()!;
  try {
    await page.getByRole("button", { name: /^Check/ }).click();
    await expect(page.getByText(/Answers|Works/).first()).toBeVisible({ timeout: 20_000 });
    await page.getByRole("button", { name: /^Test/ }).click();
    await expect(page.getByText("Three seconds of colors, then it went back as it was.")).toBeVisible({ timeout: 20_000 });
  } finally {
    await page.request.delete(`${API}/lights/devices/${id}`, { headers: await headers(page) });
  }
});

test("a playlist's own picture: chosen in its menu, then taken away", async ({ page }) => {
  test.setTimeout(90_000);
  const tracks = (await (await page.request.get("/api/v1/tracks?limit=2&sort=title")).json()) as { items: { id: string }[] };
  const playlist = (await (await call(page, "post", "/api/v1/playlists", { name: unique("Late nights"), track_ids: tracks.items.map((t) => t.id) })).json()) as { id: string; name: string };
  try {
    const neighbor = (await (await page.request.get(`${API}/for/playlist/${playlist.id}`)).json()) as { rules_available: boolean };
    test.skip(!neighbor.rules_available, "this server keeps no visualizer rules");
    await page.goto(`/playlists/${playlist.id}`);
    await page.getByRole("button", { name: `More actions for ${playlist.name}` }).click();
    await page.getByRole("menuitem", { name: "Visualizer for this playlist…" }).click();
    const dialog = page.getByTestId("viz-for-dialog");
    await expect(dialog.getByRole("heading", { name: `Visualizer for ${playlist.name}` })).toBeVisible();
    await dialog.getByRole("radio", { name: "A preset" }).check();
    await dialog.getByRole("button", { name: "Choose a preset…" }).click();
    const picker = page.getByTestId("viz-preset-picker");
    await picker.getByRole("searchbox", { name: "Search presets" }).fill("Aurora");
    await picker.getByRole("button", { name: /^Aurora By Sonara/ }).first().click(); // its row names the "Choose" button
    await dialog.getByTestId("viz-for-save").click();
    await expect(dialog).toBeHidden();
    await expect.poll(async () => ((await (await page.request.get(`${API}/for/playlist/${playlist.id}`)).json()) as { rule: { action: { preset?: string } } | null }).rule?.action.preset).toBe("builtin:aurora");

    await page.getByRole("button", { name: `More actions for ${playlist.name}` }).click();
    await page.getByRole("menuitem", { name: "Visualizer for this playlist…" }).click();
    await page.getByTestId("viz-for-dialog").getByRole("button", { name: "Take it away" }).click();
    await expect.poll(async () => ((await (await page.request.get(`${API}/for/playlist/${playlist.id}`)).json()) as { rule: unknown }).rule).toBeNull();
  } finally {
    await page.request.delete(`${API}/for/playlist/${playlist.id}`, { headers: await headers(page) }).catch(() => undefined);
    await page.request.delete(`/api/v1/playlists/${playlist.id}`, { headers: await headers(page) });
  }
});

test("a Blend's shared look: chosen by its owner, said in the dialog, turned off for oneself", async ({ page }) => {
  test.setTimeout(90_000);
  const options = (await (await page.request.get("/api/v1/blends/options")).json()) as { switches: { id: string }[] };
  const sharing = Object.fromEntries(options.switches.map((s) => [s.id, false]));
  const name = unique("Kitchen");
  const made = await call(page, "post", "/api/v1/blends", { name, type: "group", choices: { sharing, anonymous: false } });
  const id = ((await made.json()) as { id: string }).id;
  const shared = async () => ((await (await page.request.get(`${API}/for/blend/${id}`)).json()) as { shared: { action: { preset?: string } | null; off: boolean } }).shared;
  try {
    await page.goto(`/blends/${id}/playlist`);
    // before its first playlist a button, once there is one its menu
    const button = page.getByTestId("viz-for");
    const menu = page.getByRole("button", { name: `More actions for ${name}` });
    await expect(button.or(menu).first()).toBeVisible({ timeout: 30_000 });
    if (await button.isVisible()) await button.click();
    else {
      await menu.click();
      await page.getByRole("menuitem", { name: "Visualizer for this Blend…" }).click();
    }
    const dialog = page.getByTestId("viz-for-dialog");
    const section = dialog.getByRole("region", { name: `Shared with everybody in ${name}` });
    await expect(section).toContainText("Nothing yet");
    await section.getByTestId("viz-blend-share").click();
    await expect(section).not.toContainText("Music video");
    await section.getByRole("radio", { name: "A preset" }).check();
    await section.getByRole("button", { name: "Choose a preset…" }).click();
    const picker = page.getByTestId("viz-preset-picker");
    await picker.getByRole("searchbox", { name: "Search presets" }).fill("Aurora");
    await picker.getByRole("button", { name: /^Aurora By Sonara/ }).first().click();
    await section.getByTestId("viz-blend-share-save").click();
    await expect(section).toContainText("Chosen by you");
    await expect.poll(async () => (await shared()).action?.preset).toBe("builtin:aurora");
    await section.getByRole("switch", { name: "Show the Blend’s look to me" }).click();
    await expect.poll(async () => (await shared()).off).toBe(true);
    await section.getByRole("button", { name: "Stop sharing" }).click();
    await expect.poll(async () => (await shared()).action).toBeNull();
  } finally {
    await page.request.delete(`/api/v1/blends/${id}`, { headers: await headers(page) });
  }
});
