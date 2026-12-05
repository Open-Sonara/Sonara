import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";
import { login, unique, waitForLibrary } from "./helpers";

/**
 * Phase 36 (Sonara Quality), QP: create a shared quality profile with tiers (one added, named, given a format and
 * moved by keyboard), preview it on the library, assign it to a recording from the track page, and check the
 * effective profile through the API; the Quality settings page explains its destructive settings and asks before
 * turning one on. Each test removes what it created and changes no setting.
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

test.describe("Sonara Quality profiles", () => {
  test.beforeEach(async ({ page }) => {
    await login(page);
  });

  test("create a profile with tiers, reorder them by keyboard, and assign it to a recording", async ({ page }) => {
    const name = unique("E2E ladder");
    let profileId: string | null = null;
    let trackId: string | null = null;
    try {
      await page.goto("/quality/profiles");
      await expect(page.getByTestId("quality-profiles-page")).toBeVisible();
      const officials = page.getByRole("region", { name: "Official" });
      await expect(officials.getByTestId("quality-profile-row").first()).toBeVisible();
      await expect(officials.getByRole("button", { name: /^Delete / })).toHaveCount(0);
      await noSeriousViolations(page, '[data-testid="quality-profiles-page"]');

      await page.getByTestId("quality-profile-new").click();
      const dialog = page.getByTestId("quality-profile-dialog");
      await dialog.getByTestId("quality-profile-name").fill(name);
      await dialog.getByLabel("Everyone (can be assigned)").check();
      const cards = dialog.getByTestId("tier-card");
      const before = await cards.count();
      await dialog.getByTestId("tier-add").click();
      await expect(cards).toHaveCount(before + 1);
      const added = cards.nth(before);
      await added.getByTestId("tier-label").fill("Opus archive");
      await added.getByLabel("Opus", { exact: true }).check();

      // The handle reorders by keyboard: Home moves the tier to the top, the arrow keys one place.
      await added.getByTestId("tier-handle").focus();
      await page.keyboard.press("Home");
      await expect(cards.first()).toHaveAttribute("aria-label", "1. Opus archive");
      await page.keyboard.press("ArrowDown");
      await expect(cards.nth(1)).toHaveAttribute("aria-label", "2. Opus archive");
      await expect(dialog.getByRole("status")).toHaveText(`Opus archive moved to position 2 of ${before + 1}.`);

      await dialog.getByTestId("profile-preview-run").click();
      await expect(dialog.getByTestId("profile-preview").getByText(/available recordings/)).toBeVisible();
      await noSeriousViolations(page, '[data-testid="quality-profile-dialog"]');

      const created = page.waitForResponse((r) => new URL(r.url()).pathname === "/api/v1/quality/profiles" && r.request().method() === "POST");
      await dialog.getByTestId("quality-profile-save").click();
      const response = await created;
      expect(response.status(), await response.text()).toBe(201);
      const body = (await response.json()) as { id: string; settings: { tiers: { label: string; rules: { codecs: string[] }[] }[] } };
      profileId = body.id;
      expect(body.settings.tiers[1]).toMatchObject({ label: "Opus archive", rules: [{ codecs: ["opus"] }] });
      await expect(dialog).toHaveCount(0);
      await expect(page.getByRole("region", { name: "For everyone" }).getByText(name)).toBeVisible();

      await waitForLibrary(page.request, 1);
      const tracks = (await (await page.request.get("/api/v1/tracks?limit=1")).json()) as { items: { id: string }[] };
      test.skip(tracks.items.length === 0, "Needs a track on the stack.");
      trackId = tracks.items[0].id;
      await page.goto(`/tracks/${trackId}`);
      const part = page.getByTestId("track-quality-profile");
      await expect(part).toBeVisible();
      await part.getByTestId("track-quality-profile-select").click();
      await page.getByRole("option", { name }).click();
      await expect(part.getByText(`“${name}”, from this recording.`)).toBeVisible();
      await expect(part.getByText("Desired tier")).toBeVisible();

      const effective = (await (await page.request.get(`/api/v1/quality/effective?track_id=${trackId}`)).json()) as Record<string, { profile_id: string; source: string }>;
      expect(effective[trackId]).toMatchObject({ profile_id: profileId, source: "track" });
    } finally {
      const headers = { "X-CSRF-Token": await csrf(page) };
      if (trackId && profileId) await page.request.put(`/api/v1/tracks/${trackId}/quality/profile`, { data: { profile_id: null }, headers });
      if (profileId) await page.request.delete(`/api/v1/quality/profiles/${profileId}`, { headers });
    }
  });

  test("the settings page explains destructive settings and asks before turning one on", async ({ page }) => {
    await page.goto("/quality/settings");
    await expect(page.getByTestId("quality-settings-page")).toBeVisible();
    const form = page.getByTestId("quality-settings-form");
    await expect(form).toBeVisible();
    for (const group of ["Analysis and verification", "When background work runs", "Upgrades", "Backups of replaced audio", "Notifications and history"]) {
      await expect(form.getByRole("group", { name: group })).toBeVisible();
    }
    await expect(form.getByText(/Expired backups will be deleted without asking/)).toBeVisible();
    await noSeriousViolations(page, '[data-testid="quality-settings-page"]');

    const cleanup = page.getByTestId("quality-setting-automatic_cleanup");
    test.skip((await cleanup.getAttribute("aria-checked")) === "true", "Automatic cleanup is already on here.");
    await cleanup.click();
    await page.getByTestId("quality-settings-save").click();
    const confirm = page.getByRole("alertdialog");
    await expect(confirm.getByText("Let Sonara act on its own?")).toBeVisible();
    await expect(confirm.getByText(/Delete expired backups automatically:/)).toBeVisible();
    await confirm.getByRole("button", { name: "Cancel" }).click();
    await expect(confirm).toHaveCount(0);
    // Nothing was saved.
    const saved = (await (await page.request.get("/api/v1/settings/quality")).json()) as { automatic_cleanup: boolean };
    expect(saved.automatic_cleanup).toBe(false);
  });
});
