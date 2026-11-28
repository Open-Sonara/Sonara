import { expect, test, type Page } from "@playwright/test";
import { findAlbum, login } from "./helpers";

/**
 * Sonara Connect between two browsers signed in as the same listener. Needs the gateway: the socket is
 * `/ws/connect` on the page's own origin (CSP `connect-src 'self'`), which `pnpm dev` doesn't route.
 */

async function csrf(page: Page): Promise<string> {
  return (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "";
}

async function storedDeviceId(page: Page): Promise<string> {
  const read = () => page.evaluate(() => Object.entries(window.localStorage).find(([k]) => k.startsWith("sonara.connect.device."))?.[1] ?? null);
  await expect.poll(read, { timeout: 15_000, message: "the browser registers itself as a device" }).not.toBeNull();
  return (await read())!;
}

function watchCsp(page: Page, violations: string[]) {
  page.on("console", (message) => {
    if (/Content Security Policy/i.test(message.text())) violations.push(message.text());
  });
}

test.describe("Sonara Connect", () => {
  test("moves playback between two browsers and controls one from the other", async ({ browser, baseURL }) => {
    const contextA = await browser.newContext({ baseURL, viewport: { width: 1280, height: 800 } });
    const contextB = await browser.newContext({ baseURL, viewport: { width: 1280, height: 800 } });
    const a = await contextA.newPage();
    const b = await contextB.newPage();
    const violations: string[] = [];
    watchCsp(a, violations);
    watchCsp(b, violations);
    const devices: string[] = [];
    let token = "";
    try {
      await login(a);
      await login(b);
      token = await csrf(a);
      const barA = a.getByTestId("player-bar");
      const barB = b.getByTestId("player-bar");
      for (const bar of [barA, barB]) {
        await expect(bar.getByTestId("device-picker"), "Connect needs the gateway, which routes /ws/*").toHaveAttribute("data-status", "connected", { timeout: 20_000 });
      }
      const idA = await storedDeviceId(a);
      const idB = await storedDeviceId(b);
      devices.push(idA, idB);
      expect(idA).not.toBe(idB);
      for (const [id, name] of [
        [idA, "E2E Connect A"],
        [idB, "E2E Connect B"],
      ]) {
        expect((await a.request.patch(`/api/v1/devices/${id}`, { data: { name }, headers: { "X-CSRF-Token": token } })).ok()).toBeTruthy();
      }

      const album = await findAlbum(a.request, 2);
      test.skip(!album, "Needs an album. Set E2E_LIBRARY_PATH when running the setup project.");

      // A plays; B sees it and becomes a remote for A.
      await a.goto(`/albums/${album!.id}`);
      await expect(barA.getByTestId("device-picker")).toHaveAttribute("data-status", "connected", { timeout: 20_000 });
      await a.getByTestId("collection-play").click();
      const playA = barA.getByTestId("player-play-pause");
      const playB = barB.getByTestId("player-play-pause");
      await expect(playA).toHaveAttribute("aria-label", "Pause");
      const title = (await barA.getByTestId("now-playing").locator("a, p").first().textContent())!.trim();
      await expect(barB.getByTestId("connect-remote-banner")).toHaveText("Playing on E2E Connect A");
      await expect(barB.getByTestId("now-playing")).toContainText(title);
      await expect(playB).toHaveAttribute("aria-label", "Pause");

      // Remote pause from B reaches A.
      await playB.click();
      await expect(playA).toHaveAttribute("aria-label", "Play");
      await expect(playB).toHaveAttribute("aria-label", "Play");

      // A, paused, moves to 0:08 (a known position that doesn't depend on decoding speed).
      const seekA = barA.getByRole("slider", { name: "Seek" });
      await seekA.focus();
      await a.keyboard.press("Home");
      for (let i = 0; i < 8; i++) await a.keyboard.press("ArrowRight");
      await expect(seekA).toHaveAttribute("aria-valuetext", /^0:08 of /);
      // B follows A's position.
      await expect(barB.getByRole("slider", { name: "Seek" })).toHaveAttribute("aria-valuetext", /^0:08 of /);

      // Transfer A → B from A's device menu: B loads the queue and continues at A's position.
      await barA.getByTestId("device-picker").click();
      const popover = a.getByTestId("device-popover");
      await expect(popover.getByTestId("device-option-self")).toContainText("This browser");
      // Earlier specs leave offline devices behind until the run's teardown: the list must stay on-screen and scroll.
      const box = await popover.boundingBox();
      expect(box && box.y >= 0 && box.y + box.height <= 800, "the device menu fits in the viewport").toBeTruthy();
      await popover.getByRole("button", { name: "Play on E2E Connect B" }).click();
      await expect(barA.getByTestId("connect-remote-banner")).toHaveText("Playing on E2E Connect B");
      await expect(barB.getByTestId("connect-remote-banner")).toHaveCount(0);
      await expect(barB.getByTestId("now-playing")).toContainText(title);
      await expect(barB.getByRole("slider", { name: "Seek" })).toHaveAttribute("aria-valuetext", /^0:(0[89]|1[0-2]) of /);
      await expect(playB).toHaveAttribute("aria-label", "Pause");

      // And A now controls B: a remote pause from A reaches B.
      await expect(playA).toHaveAttribute("aria-label", "Pause");
      await playA.click();
      await expect(playB).toHaveAttribute("aria-label", "Play");

      // The device menu lists offline devices honestly; Settings → Devices marks this one.
      await b.goto("/settings/devices");
      const self = b.getByTestId("device-row").filter({ hasText: "This device" });
      await expect(self).toContainText("E2E Connect B");
      expect(violations).toEqual([]);
    } finally {
      // Leave the pages first so their sockets close; removing an open device makes it register again.
      await a.goto("about:blank").catch(() => {});
      await b.goto("about:blank").catch(() => {});
      for (const id of devices) {
        const response = await contextA.request.delete(`/api/v1/devices/${id}`, { headers: { "X-CSRF-Token": token } });
        expect([204, 404]).toContain(response.status());
      }
      if (devices.length > 0) {
        const left = (await (await contextA.request.get("/api/v1/devices")).json()) as { items: { id: string }[] };
        expect(left.items.map((d) => d.id).filter((id) => devices.includes(id))).toEqual([]);
      }
      await contextA.close();
      await contextB.close();
    }
  });
});
