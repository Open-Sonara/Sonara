import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";
import { login } from "./helpers";

/**
 * Phase 37 (Sonara Watch), WD: Release Radar, the playlists Watch keeps and the Discovery Inbox. Only the signed-in
 * person's own Watch preferences, generated playlists and inbox decisions are changed, and each is put back.
 */

const TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"];

interface Prefs {
  radar: { enabled: boolean } & Record<string, unknown>;
  generated_playlists: Record<string, boolean>;
}

interface InboxItem {
  item_key: string;
  title: string;
  actions: string[];
}

async function noSeriousViolations(page: Page, include: string) {
  await page.waitForTimeout(300);
  const result = await new AxeBuilder({ page }).withTags(TAGS).include(include).analyze();
  const blocking = result.violations.filter((v) => v.impact === "serious" || v.impact === "critical");
  expect(blocking.map((v) => `${v.id}: ${v.help}`)).toEqual([]);
}

async function headers(page: Page): Promise<Record<string, string>> {
  const token = (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "";
  return { "X-CSRF-Token": token };
}

async function prefs(page: Page): Promise<Prefs> {
  const response = await page.request.get("/api/v1/watch/preferences");
  expect(response.ok()).toBeTruthy();
  return (await response.json()) as Prefs;
}

test.describe("Sonara Watch: Release Radar and the Discovery Inbox", () => {
  let before: Prefs | null = null;

  test.beforeEach(async ({ page }) => {
    await login(page);
    before = await prefs(page);
  });

  test.afterEach(async ({ page }) => {
    if (!before) return;
    const h = await headers(page);
    // Put Radar and the generated playlists back as they were (a playlist this test made is deleted, not kept).
    const now = await prefs(page);
    if (now.radar.enabled !== before.radar.enabled) {
      await page.request.put("/api/v1/watch/playlists/generated/release_radar", { data: { enabled: before.radar.enabled, keep: false }, headers: h });
    }
    for (const [key, on] of Object.entries(now.generated_playlists)) {
      if (on && !before.generated_playlists[key]) await page.request.put(`/api/v1/watch/playlists/generated/${key}`, { data: { enabled: false, keep: false }, headers: h });
    }
    await page.request.put("/api/v1/watch/preferences", { data: { radar: before.radar }, headers: h });
  });

  test("the Watch center lists both pages", async ({ page }) => {
    await page.goto("/watch");
    const nav = page.getByRole("navigation", { name: "Watch" });
    await expect(nav.getByRole("link", { name: "Release Radar" })).toHaveAttribute("href", "/watch/radar");
    await expect(nav.getByRole("link", { name: "Discovery Inbox" })).toHaveAttribute("href", "/watch/inbox");
  });

  test("Release Radar turns on, opens as a playlist and keeps what can't play beside it", async ({ page }) => {
    const h = await headers(page);
    await page.goto("/watch/radar");
    const radar = page.getByTestId("release-radar");
    await expect(radar.getByRole("heading", { name: "Release Radar", level: 2 })).toBeVisible();
    // Off by default; an account that already has it on keeps it.
    if (!before?.radar.enabled) await radar.getByRole("button", { name: "Turn on Release Radar" }).click();
    await expect(radar.getByTestId("radar-meta")).toBeVisible();
    await expect(radar.getByRole("heading", { name: /In your Radar/ })).toBeVisible();
    // Suggestions (on by default) sit apart from the playlist and say they can't play here.
    if (before?.radar.include_suggestions !== false) {
      await expect(radar.getByTestId("radar-suggestions")).toContainText("Not in your library yet");
      await expect(radar.getByTestId("radar-suggestions").getByTestId("radar-entry")).toHaveCount(0);
    }
    await noSeriousViolations(page, '[data-testid="release-radar"]');
    await radar.getByRole("link", { name: "Open the playlist" }).click();
    await expect(page).toHaveURL(/\/playlists\/[^/]+$/);
    await expect(page.getByRole("heading", { level: 1, name: "Release Radar" })).toBeVisible();
    // Its rules belong to Watch: the smart playlist editor's save is refused.
    const view = (await (await page.request.get("/api/v1/watch/radar")).json()) as { playlist_id: string };
    const edit = await page.request.put(`/api/v1/smart-playlists/${view.playlist_id}`, { data: { rules: { match: "all", rules: [{ field: "title", op: "contains", value: "x" }] } }, headers: h });
    expect(edit.status()).toBe(409);
  });

  test("a generated playlist turns on from the settings", async ({ page }) => {
    test.skip(Boolean(before?.generated_playlists.this_week), "New This Week is already on for this account.");
    await page.goto("/watch/settings");
    const section = page.getByTestId("generated-playlists");
    await expect(section).toBeVisible();
    const row = section.locator('[data-testid="generated-playlist"][data-key="this_week"]');
    await row.getByRole("switch", { name: "New This Week" }).click();
    await expect(row.getByRole("link", { name: "Open “New This Week”" })).toBeVisible();
    await expect(row.getByRole("checkbox", { name: "List each recording once" })).toBeChecked();
    await noSeriousViolations(page, '[data-testid="discovery-settings"]');
  });

  test("the Discovery Inbox triages: select, dismiss, find it among the dismissed and restore it", async ({ page }) => {
    await page.goto("/watch/inbox");
    const inbox = page.getByTestId("discovery-inbox");
    await expect(inbox.getByRole("heading", { name: "Discovery Inbox", level: 2 })).toBeVisible();
    await expect(inbox.getByRole("tablist", { name: "Which items" })).toBeVisible();
    await noSeriousViolations(page, '[data-testid="discovery-inbox"]');
    const open = (await (await page.request.get("/api/v1/watch/discoveries?limit=50")).json()) as { items: InboxItem[] };
    const item = open.items.find((i) => i.actions.includes("dismiss"));
    if (!item) {
      await expect(inbox.getByText("Nothing new")).toBeVisible();
      test.skip(true, "The stack has nothing in the Discovery Inbox (it needs followed artists with catalog activity).");
      return;
    }
    const h = await headers(page);
    try {
      const card = inbox.locator(`[data-testid="inbox-item"][data-key="${item.item_key}"]`);
      await card.getByRole("checkbox").check();
      await expect(inbox.getByTestId("inbox-bulk")).toContainText("1 selected");
      await card.getByRole("button", { name: "Dismiss" }).click();
      await expect(card).toHaveCount(0);
      await inbox.getByTestId("inbox-state-dismissed").click();
      const dismissed = inbox.locator(`[data-testid="inbox-item"][data-key="${item.item_key}"]`);
      await expect(dismissed).toBeVisible();
      await dismissed.getByRole("button", { name: "Restore" }).click();
      await expect(dismissed).toHaveCount(0);
      // Snoozing asks until when.
      await inbox.getByTestId("inbox-state-open").click();
      await inbox.locator(`[data-testid="inbox-item"][data-key="${item.item_key}"]`).getByRole("button", { name: "Snooze…" }).click();
      const dialog = page.getByRole("dialog", { name: "Snooze this item" });
      await dialog.getByRole("radio", { name: "Until tomorrow" }).check();
      await dialog.getByRole("button", { name: "Snooze" }).click();
      await expect(inbox.locator(`[data-testid="inbox-item"][data-key="${item.item_key}"]`)).toHaveCount(0);
    } finally {
      await page.request.post(`/api/v1/watch/discoveries/${encodeURIComponent(item.item_key)}/restore`, { headers: h });
    }
  });

  test("Radar and the inbox need a session", async ({ page, playwright }) => {
    const anonymous = await playwright.request.newContext({ baseURL: new URL(page.url()).origin });
    for (const path of ["/api/v1/watch/radar", "/api/v1/watch/discoveries", "/api/v1/watch/playlists/generated"]) {
      expect((await anonymous.get(path)).status()).toBe(401);
    }
    await anonymous.dispose();
  });
});
