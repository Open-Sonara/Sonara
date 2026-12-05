import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";
import { login, unique } from "./helpers";

/**
 * Phase 37 (Sonara Watch), monitoring profiles: copy an official profile on `/watch/profiles`, edit the copy's Watch
 * keys (what happens to albums, reminders, music videos) and see it under Yours while the official one stays as it
 * was; the effective settings say where each value comes from. The copy is deleted afterwards, so the spec depends on
 * nothing other specs leave behind and leaves nothing behind.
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

interface ProfileBody {
  id: string;
  name: string;
  official: boolean;
  official_key: string | null;
  editable: boolean;
  settings: Record<string, unknown>;
}

test.describe("Sonara Watch monitoring profiles", () => {
  test.beforeEach(async ({ page }) => {
    await login(page);
  });

  test("copy an official profile, edit the copy, and the official one stays as it was", async ({ page }) => {
    const name = unique("E2E release day");
    let copyId: string | null = null;
    try {
      await page.goto("/watch/profiles");
      await expect(page.getByTestId("watch-profiles-page")).toBeVisible();
      await expect(page.getByRole("navigation", { name: "Watch" }).getByRole("link", { name: "Monitoring profiles" })).toHaveAttribute("aria-current", "page");
      await expect(page.getByTestId("watch-effective")).toContainText("How your settings combine");
      await expect(page.getByTestId("watch-effective-acquisition_mode")).toBeVisible();

      const official = page.getByTestId("watch-profiles-official").locator('[data-official-key="release_day_collector"]');
      await expect(official).toContainText("Release Day Collector");
      await expect(official).toContainText("Official");
      // Official profiles can't be edited or deleted, only copied
      await expect(official.getByRole("button", { name: /^Edit / })).toHaveCount(0);
      await expect(official.getByRole("button", { name: /^Delete / })).toHaveCount(0);
      await noSeriousViolations(page, '[data-testid="watch-profiles-page"]');

      const listed = (await (await page.request.get("/api/v1/collection-profiles")).json()) as { items: ProfileBody[] };
      const original = listed.items.find((p) => p.official_key === "release_day_collector");
      expect(original, "the official Release Day Collector profile").toBeTruthy();

      const copied = page.waitForResponse((r) => /\/api\/v1\/collection-profiles\/[^/]+\/copy$/.test(r.url()) && r.request().method() === "POST");
      await official.getByTestId("watch-profile-copy").click();
      const copy = (await (await copied).json()) as ProfileBody;
      copyId = copy.id;
      expect(copy).toMatchObject({ official: false, editable: true, name: "Release Day Collector (copy)" });

      const dialog = page.getByTestId("watch-profile-dialog");
      await expect(dialog).toBeVisible();
      const form = dialog.getByTestId("profile-form");
      await expect(form.getByTestId("profile-name")).toHaveValue("Release Day Collector (copy)");
      await form.getByTestId("profile-name").fill(name);
      const watch = form.getByTestId("profile-watch");
      await expect(watch).toBeVisible();
      await watch.getByTestId("profile-action-album").click();
      await page.getByRole("option", { name: "Notify only" }).click();
      await watch.getByTestId("profile-reminder-offsets").fill("abc");
      await expect(watch).toContainText("whole numbers of days");
      await watch.getByTestId("profile-reminder-offsets").fill("3, 0");
      await watch.getByTestId("profile-video-policy").click();
      await page.getByRole("option", { name: "Link to the video only" }).click();
      await noSeriousViolations(page, '[data-testid="watch-profile-dialog"]');

      const saved = page.waitForResponse((r) => r.url().endsWith(`/api/v1/collection-profiles/${copy.id}`) && r.request().method() === "PATCH");
      await form.getByTestId("profile-save").click();
      const body = (await (await saved).json()) as ProfileBody;
      expect(body.name).toBe(name);
      expect(body.settings).toMatchObject({ reminder_offsets: [3, 0], video_policy: "external" });
      expect((body.settings.actions as Record<string, string>).album).toBe("notify");
      await expect(dialog).toBeHidden();

      const mine = page.getByTestId("watch-profiles-yours").getByTestId("watch-profile-row").filter({ hasText: name });
      await expect(mine).toContainText("Albums: Notify only");
      await expect(mine.getByRole("button", { name: `Edit ${name}` })).toBeVisible();

      const after = (await (await page.request.get("/api/v1/collection-profiles")).json()) as { items: ProfileBody[] };
      expect(after.items.find((p) => p.id === original!.id)?.settings).toEqual(original!.settings);
    } finally {
      if (copyId) await page.request.delete(`/api/v1/collection-profiles/${copyId}`, { headers: { "X-CSRF-Token": await csrf(page) } });
    }
  });

  test("your Watch data: the export link and what deleting removes, asked first", async ({ page }) => {
    await page.goto("/watch/settings");
    const data = page.getByTestId("watch-data");
    await expect(data).toBeVisible();
    await expect(data.getByTestId("watch-data-export")).toHaveAttribute("href", "/api/v1/me/export");
    await data.getByTestId("watch-data-delete-all").click();
    const confirm = page.getByRole("alertdialog");
    await expect(confirm).toContainText("never their music");
    // Cancelling deletes nothing
    await confirm.getByRole("button", { name: "Cancel" }).click();
    await expect(confirm).toBeHidden();
    await noSeriousViolations(page, '[data-testid="watch-settings-automation"]');
  });
});
