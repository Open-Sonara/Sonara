import { expect, test, type Locator, type Page } from "@playwright/test";
import { findAlbum, login } from "./helpers";

/**
 * The player bar redesign: a quiet quality chip by the track (never clipped), grouped controls that move into
 * "More" instead of clipping, one active style for every toggle, and the line seek bar with times in the UI font.
 */

const clipped = (el: Locator) => el.evaluate((node) => node.scrollWidth > node.clientWidth);

async function playSomething(page: Page) {
  const album = await findAlbum(page.request, 1);
  test.skip(!album, "Needs an album.");
  await page.goto(`/albums/${album!.id}`);
  await page.getByTestId("collection-play").click();
  await expect(page.getByTestId("player-bar").getByRole("button", { name: "Pause" })).toBeVisible({ timeout: 20_000 });
}

async function pause(page: Page) {
  await page.getByTestId("player-bar").getByRole("button", { name: "Pause" }).click().catch(() => undefined);
}

test.describe("the player bar", () => {
  test.beforeEach(async ({ page }) => {
    await login(page);
  });

  test("at 1024 px: the quality chip is never clipped, and what doesn't fit moves into More", async ({ page }) => {
    await page.setViewportSize({ width: 1024, height: 768 });
    await playSomething(page);
    const bar = page.getByTestId("player-bar");
    const chip = bar.getByTestId("stream-quality");
    await expect(chip).toBeVisible();
    await expect(chip).toHaveText(/^\S+( [\d./]+)?$/);
    expect(await clipped(chip)).toBe(false);
    // Neutral: not the accent color.
    const accent = await page.evaluate(() => getComputedStyle(document.documentElement).getPropertyValue("--brand").trim());
    expect(await chip.evaluate((el) => getComputedStyle(el).color)).not.toBe(accent);
    await expect(chip).toHaveAttribute("aria-label", /^Stream quality: /);

    // The controls fit: nothing clips or wraps; full screen (and devices, with Connect) are in More.
    const extras = bar.locator("[data-pb-extras]");
    expect(await clipped(extras)).toBe(false);
    await expect(extras).toHaveAttribute("data-collapsed", /fullscreen/);
    await expect(bar.getByRole("button", { name: "Full-screen player" })).toHaveCount(0);
    await bar.getByTestId("player-more").click();
    const more = page.getByTestId("player-more-popover");
    await expect(more.getByTestId("more-fullscreen")).toBeVisible();
    await expect(more.getByText("Speed (pitch kept)")).toBeVisible();
    await more.getByTestId("more-fullscreen").click();
    await expect(page.getByRole("dialog", { name: "Now playing" })).toBeVisible();
    await page.keyboard.press("Escape");
    await pause(page);
  });

  test("at 1440 px: everything in the row, one active style for every view, and the line seek bar", async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    await playSomething(page);
    const bar = page.getByTestId("player-bar");
    const extras = bar.locator("[data-pb-extras]");
    await expect(extras).not.toHaveAttribute("data-collapsed", /./);
    await expect(bar.getByRole("button", { name: "Full-screen player" })).toBeVisible();
    expect(await clipped(bar.getByTestId("stream-quality"))).toBe(false);

    // Every view toggle: the accent icon and the same dot.
    const styleOf = (el: Locator) => el.evaluate((node) => ({ color: getComputedStyle(node).color, dots: node.querySelectorAll("span.rounded-full.bg-brand").length }));
    const views = [bar.getByTestId("player-now-playing-toggle"), bar.getByTestId("player-lyrics-toggle"), bar.getByTestId("player-queue-toggle")];
    const pressed: { color: string; dots: number }[] = [];
    for (const view of views) {
      await view.click();
      await expect(view).toHaveAttribute("aria-pressed", "true");
      await page.mouse.move(0, 0);
      // After the color transition (150 ms), without the hover tint.
      await page.waitForTimeout(400);
      pressed.push(await styleOf(view));
    }
    expect(new Set(pressed.map((p) => p.color)).size).toBe(1);
    expect(pressed.every((p) => p.dots === 1)).toBe(true);
    // Not pressed: no dot (lyrics no longer carries an extra "has lyrics" dot).
    await expect(views[1]).toHaveAttribute("aria-pressed", "false");
    expect((await styleOf(views[1])).dots).toBe(0);
    // Close the panel again, and wait until the layout (kept on the server) says so, for the next tests.
    await views[2].click();
    await expect(page.getByTestId("right-panel")).toHaveCount(0);
    await expect
      .poll(async () => ((await (await page.request.get("/api/v1/me/workspace")).json()) as { layout: { right: { open: boolean } } }).layout.right.open, { timeout: 10_000 })
      .toBe(false);

    // The seek line: no thumb at rest, times in the UI font with tabular numerals.
    const seek = bar.getByTestId("plain-seek");
    if (await seek.count()) {
      const thumb = seek.getByRole("slider", { name: "Seek" });
      await page.mouse.move(0, 0);
      await expect.poll(() => thumb.evaluate((el) => getComputedStyle(el).opacity)).toBe("0");
      await seek.hover();
      await expect.poll(() => thumb.evaluate((el) => getComputedStyle(el).opacity)).toBe("1");
    }
    const elapsed = bar.getByTestId("seek-elapsed");
    expect(await elapsed.evaluate((el) => getComputedStyle(el).fontFamily)).not.toMatch(/mono/i);
    expect(await elapsed.evaluate((el) => getComputedStyle(el).fontVariantNumeric)).toContain("tabular-nums");
    // The volume is a slim line with the same hidden-until-hover thumb.
    const volume = bar.getByTestId("volume-control").getByRole("slider", { name: "Volume" });
    await page.mouse.move(0, 0);
    await expect.poll(() => volume.evaluate((el) => getComputedStyle(el).opacity)).toBe("0");
    await pause(page);
  });
});
