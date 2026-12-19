import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";
import { findAlbum, login, waitForLibrary } from "./helpers";

/**
 * Phase 36 (Sonara Quality), streaming and storage: the player's quality display says what is actually delivered (the
 * asset sent, never "lossless" for a lossy delivery, Hi-Res only for lossless), the playback quality mode in Settings →
 * Playback, Storage optimization (estimates labelled so) and a track's storage and playback. The listener's
 * preferences are put back afterwards; nothing is removed.
 */

const TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"];

async function csrf(page: Page): Promise<string> {
  return (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "";
}

async function noSeriousViolations(page: Page, include: string) {
  await page.waitForTimeout(300);
  const result = await new AxeBuilder({ page }).withTags(TAGS).include(include).analyze();
  const blocking = result.violations.filter((v) => v.impact === "serious" || v.impact === "critical");
  expect(blocking.map((v) => `${v.id}: ${v.help}`)).toEqual([]);
}

interface StreamInfo {
  audio_file_id: string;
  codec: string;
  lossless: boolean;
  transcoded: boolean;
  bit_depth: number | null;
  sample_rate_hz: number | null;
  mode: string;
  fallback: boolean;
}

test.describe("Sonara Quality: streaming and storage", () => {
  test.beforeEach(async ({ page }) => {
    await login(page);
  });

  test("the player's quality chip describes what is delivered, never lossless for a lossy stream", async ({ page }) => {
    const album = await findAlbum(page.request, 1);
    test.skip(!album, "Needs an album.");
    await page.goto(`/albums/${album!.id}`);
    // The answer the chip gets (with this browser's formats): the asset sent and the honest facts of it.
    const answer = page.waitForResponse((r) => r.url().includes("/stream-info") && r.request().method() === "GET" && r.ok());
    await page.getByTestId("collection-play").click();
    const info = (await (await answer).json()) as StreamInfo;
    const bar = page.getByTestId("player-bar");
    await expect(bar.getByRole("button", { name: "Pause" })).toBeVisible({ timeout: 20_000 });
    const chip = bar.getByTestId("stream-quality");
    await expect(chip).toBeVisible();
    const label = (await chip.getAttribute("aria-label")) ?? "";
    expect(label).toMatch(/^Stream quality: /);

    expect(info.audio_file_id).toMatch(/^[0-9a-f-]{36}$/);
    expect(info.fallback).toBe(false);
    if (!info.lossless) {
      expect(info.bit_depth).toBeNull();
      expect(label).toMatch(/lossy/);
      expect(label).not.toMatch(/(^|[^-])lossless/i);
      expect(label).not.toContain("Hi-Res");
    } else {
      expect(label).toMatch(/lossless/);
    }
    await page.getByTestId("player-bar").getByRole("button", { name: "Pause" }).click();
  });

  test("the playback quality mode is saved, applies to stream info, and is put back", async ({ page }) => {
    const before = await (await page.request.get("/api/v1/me/preferences")).json();
    const headers = { "X-CSRF-Token": await csrf(page) };
    try {
      await page.goto("/settings/playback");
      const section = page.locator("#playback-mode");
      await expect(section.getByRole("heading", { name: "Playback quality mode" })).toBeVisible();
      await expect(section.getByTestId("adaptive-not-built")).toContainText("isn’t built");
      await section.getByRole("radio", { name: /^Original quality only/ }).click();
      // Original quality only never plays another version.
      await expect(section.getByRole("switch", { name: /Play another version/ })).toBeDisabled();
      await section.getByRole("radio", { name: /^Balanced/ }).click();
      await expect(section.getByRole("switch", { name: /Play another version/ })).toBeEnabled();
      await section.getByRole("button", { name: "Save", exact: true }).click();
      await expect(page.getByText("Playback mode saved")).toBeVisible();
      // The streaming quality form says the mode picks the quality now.
      await expect(page.getByTestId("mode-overrides-quality")).toContainText("Balanced");
      await waitForLibrary(page.request, 1);
      const tracks = (await (await page.request.get("/api/v1/tracks?limit=1")).json()) as { items: { id: string }[] };
      if (tracks.items.length > 0) {
        const info = (await (await page.request.get(`/api/v1/tracks/${tracks.items[0].id}/stream-info`)).json()) as StreamInfo;
        expect(info.mode).toBe("balanced");
      }
      await noSeriousViolations(page, "#playback-mode");
    } finally {
      await page.request.put("/api/v1/me/preferences", {
        data: { ...before, theme_id: undefined, preferences: { ...before.preferences, playback: { ...(before.preferences?.playback ?? {}), quality_mode: before.preferences?.playback?.quality_mode ?? "custom", alternate_assets: before.preferences?.playback?.alternate_assets ?? true } } },
        headers,
      });
    }
  });

  test("Storage optimization shows estimates, labelled so, and links where things are handled", async ({ page }) => {
    await page.goto("/quality");
    await page.getByRole("navigation", { name: "Quality" }).getByRole("link", { name: "Storage optimization" }).click();
    await expect(page).toHaveURL(/\/quality\/storage$/);
    const summary = page.getByTestId("optimization-summary");
    await expect(summary).toContainText("Estimated savings");
    await expect(summary).toContainText("real savings can differ");
    await expect(summary).toContainText("Originals are never deleted here");
    const items = page.getByTestId("optimization-item");
    await expect(items).toHaveCount(12);
    // Suspected lossy sources never count as savings.
    await expect(page.locator('[data-kind="suspected_lossy_sources"]')).not.toContainText("(estimated)");
    await noSeriousViolations(page, '[data-testid="storage-optimization"]');
  });

  test("a track page shows where its audio is stored and what plays where", async ({ page }) => {
    await waitForLibrary(page.request, 1);
    const tracks = (await (await page.request.get("/api/v1/tracks?limit=1")).json()) as { items: { id: string }[] };
    test.skip(tracks.items.length === 0, "Needs a track on the stack.");
    await page.goto(`/tracks/${tracks.items[0].id}`);
    const part = page.getByTestId("track-quality-storage");
    await expect(part).toBeVisible();
    await expect(part.getByTestId("plays-local")).not.toBeEmpty();
    await expect(part.getByTestId("storage-asset").first()).toBeVisible();
    await noSeriousViolations(page, '[data-testid="track-quality"]');
  });
});
