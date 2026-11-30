import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";
import { findAlbum, login, unique } from "./helpers";

/**
 * Phase 32: the advanced equalizer and songs' own EQs. The engine writes the plan each deck plays on its <audio>
 * element (data-eq-mode: default | layer | replace | bypass, data-eq-track), so the spec checks what the player
 * applies without listening to audio.
 */

const AUTOEQ = `Preamp: -6.2 dB
Filter 1: ON LSC Fc 105 Hz Gain 5.5 dB Q 0.70
Filter 2: ON PK Fc 1170 Hz Gain -2.3 dB Q 1.29
Filter 3: ON PK Fc 3150 Hz Gain 4.1 dB Q 2.50
Filter 4: ON HSC Fc 10000 Hz Gain -3.0 dB Q 0.70
Filter 5: ON BP Fc 500 Hz Q 2`;

async function csrf(page: Page): Promise<string> {
  return (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "";
}

/** Puts the default EQ back to flat (other specs expect it) and removes songs' own EQs made here. */
async function resetEq(page: Page) {
  const headers = { "X-CSRF-Token": await csrf(page) };
  const prefs = await (await page.request.get("/api/v1/me/preferences")).json();
  const bands = [32, 64, 125, 250, 500, 1000, 2000, 4000, 8000, 16000].map((freq, i) => ({ type: i === 0 ? "lowshelf" : i === 9 ? "highshelf" : "peaking", freq, gain: 0, q: i === 0 || i === 9 ? 0.707 : 1.1, enabled: true }));
  const eq = { enabled: true, auto_gain: false, preamp_db: 0, bands };
  const playback = { ...(prefs.preferences.playback ?? {}), eq_preset: "flat", eq_gains: Array(10).fill(0), eq };
  delete prefs.theme_id;
  await page.request.put("/api/v1/me/preferences", { data: { ...prefs, preferences: { ...prefs.preferences, playback } }, headers });
  const songs = await (await page.request.get("/api/v1/me/track-eq?limit=100")).json();
  for (const item of songs.items ?? []) await page.request.delete(`/api/v1/me/track-eq/${item.track.id}`, { headers });
}

async function playAlbum(page: Page) {
  // An album whose tracks decode: the one-track fixture album holds a stub file that "ends" at 0:00.
  const album = await findAlbum(page.request, 2);
  test.skip(!album, "Needs an album. Set E2E_LIBRARY_PATH when running the setup project.");
  await page.goto(`/albums/${album!.id}`);
  await page.getByTestId("collection-play").click();
  await expect(page.getByTestId("player-bar").getByRole("button", { name: "Pause" })).toBeVisible({ timeout: 20_000 });
}

async function openSoundMenu(page: Page) {
  await page.getByTestId("player-bar").getByTestId("player-more").click();
  return page.getByTestId("player-more-popover");
}

/** The deck playing (or holding) this track. */
const deckFor = (page: Page, trackId: string) => page.locator(`audio[data-testid="audio-deck"][data-eq-track="${trackId}"]`).first();

test.describe("the equalizer", () => {
  test.beforeEach(async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    await login(page);
    await resetEq(page);
  });
  test.afterEach(async ({ page }) => {
    await resetEq(page);
  });

  test("a song's own EQ: added on top, then instead of the default, then back to the default", async ({ page }) => {
    await playAlbum(page);
    await expect(page.locator('audio[data-testid="audio-deck"][data-eq-mode="default"]').first()).toBeAttached();

    let menu = await openSoundMenu(page);
    await expect(menu.getByTestId("song-eq-status")).toHaveText("This song uses the default EQ.");
    await menu.getByTestId("edit-song-eq").click();
    const dialog = page.getByTestId("eq-dialog");
    await expect(dialog.getByRole("tab", { name: "This song" })).toHaveAttribute("aria-selected", "true");
    const [created] = await Promise.all([
      page.waitForResponse((r) => r.request().method() === "PUT" && /\/api\/v1\/me\/track-eq\/[^/?]+$/.test(r.url())),
      dialog.getByRole("button", { name: "Give this song its own EQ" }).click(),
    ]);
    const deck = deckFor(page, (await created.json()).track_id);
    await expect(deck).toHaveAttribute("data-eq-mode", "layer");

    // A boost on the song's curve, then instead of the default.
    await dialog.getByRole("slider", { name: "4k Hz" }).focus();
    await page.keyboard.press("ArrowUp");
    await page.keyboard.press("ArrowUp");
    await dialog.getByRole("radio", { name: /Instead of the default EQ/ }).check();
    await expect(deck).toHaveAttribute("data-eq-mode", "replace");

    const blocking = (await new AxeBuilder({ page }).include('[data-testid="eq-dialog"]').withTags(["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"]).analyze()).violations.filter((v) => v.impact === "serious" || v.impact === "critical");
    expect(blocking.map((v) => `${v.id}: ${v.help}`)).toEqual([]);

    // Saved for this person: the settings list and the API have it.
    const stored = async () => (await (await page.request.get("/api/v1/me/track-eq")).json()) as { total: number; items: { eq: { mode: string; bands: { freq: number; gain: number }[] } }[] };
    await expect.poll(async () => (await stored()).items[0]?.eq.mode).toBe("replace");
    const saved = await stored();
    expect(saved.total).toBe(1);
    expect(saved.items[0].eq.bands.find((b) => b.freq === 4000)?.gain).toBe(2);

    await page.keyboard.press("Escape");
    menu = await openSoundMenu(page);
    await expect(menu.getByTestId("song-eq-status")).toHaveText("This song uses its own EQ instead of the default.");
    // Off bypasses every EQ, the song's too.
    await menu.getByRole("switch", { name: "Equalizer on" }).click();
    await expect(deck).toHaveAttribute("data-eq-mode", "bypass");
    await menu.getByRole("switch", { name: "Equalizer on" }).click();
    await expect(deck).toHaveAttribute("data-eq-mode", "replace");

    await menu.getByTestId("edit-song-eq").click();
    await page.getByTestId("eq-dialog").getByTestId("eq-song-remove").click();
    await expect(deck).toHaveAttribute("data-eq-mode", "default");
    await expect.poll(async () => (await (await page.request.get("/api/v1/me/track-eq")).json()).total).toBe(0);
    await page.keyboard.press("Escape");
    await page.getByTestId("player-bar").getByRole("button", { name: "Pause" }).click();
  });

  test("Settings: import Equalizer APO text, save it as a preset, compare with the EQ off", async ({ page }) => {
    await page.goto("/settings/playback");
    const section = page.locator("#equalizer");
    await expect(section.getByTestId("eq-bands")).toBeVisible();
    await section.getByRole("button", { name: "More preset actions" }).click();
    await page.getByRole("menuitem", { name: "Import…" }).click();
    const importDialog = page.getByRole("dialog", { name: "Import an equalizer curve" });
    await importDialog.getByRole("textbox", { name: "Text" }).fill(AUTOEQ);
    await expect(importDialog).toContainText("Reads 4 filters and a preamp of −6.2 dB.");
    await expect(importDialog.getByTestId("eq-import-problems")).toContainText("Line 6: band-pass filters (BP) aren’t supported");
    const name = unique("E2E headphones");
    await importDialog.getByRole("textbox", { name: /Save as a preset named/ }).fill(name);
    await importDialog.getByRole("button", { name: "Import" }).click();
    await expect(importDialog).toBeHidden();

    // The imported bands are parametric: the editor shows them with exact values.
    await expect(section.getByRole("tab", { name: "Parametric" })).toHaveAttribute("aria-selected", "true");
    await expect(section.getByTestId("eq-band")).toHaveCount(4);
    await expect(section.getByTestId("eq-node")).toHaveCount(4);
    await expect(section.getByRole("textbox", { name: "EQ preamp in decibels" })).toHaveValue("-6.2");
    await expect(section.getByTestId("eq-preset")).toContainText(name);

    // Saved with the playback settings.
    await expect
      .poll(async () => (await (await page.request.get("/api/v1/me/preferences")).json()).preferences.playback?.eq?.bands?.length)
      .toBe(4);
    await section.getByRole("switch", { name: "Equalizer" }).click();
    await expect(section).toContainText("The equalizer is off");
    await section.getByRole("switch", { name: "Equalizer" }).click();

    // Clean up the preset.
    await section.getByRole("button", { name: "More preset actions" }).click();
    await page.getByRole("menuitem", { name: `Delete “${name}”…` }).click();
    await page.getByRole("alertdialog").getByRole("button", { name: "Delete" }).click();
    await expect(section.getByTestId("eq-preset")).toContainText("Custom");
  });
});
