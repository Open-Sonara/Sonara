import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page, type Route } from "@playwright/test";
import { login } from "./helpers";

/**
 * Phase 33d: Rewind's version insights (new cards, turned off one by one), lyrics sources in an order of your choice
 * with lrc.red behind a contact address, and folders of their own for version types. Settings are put back as they
 * were; the Rewind report with the new cards comes from `page.route` (the stack's history has no covers or remixes).
 */

async function get<T>(page: Page, p: string): Promise<T> {
  const response = await page.request.get(`/api/v1${p}`);
  expect(response.ok(), `GET ${p}`).toBeTruthy();
  return (await response.json()) as T;
}

async function put(page: Page, p: string, data: unknown): Promise<void> {
  const csrf = (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "";
  expect((await page.request.put(`/api/v1${p}`, { data, headers: { "X-CSRF-Token": csrf } })).ok(), `PUT ${p}`).toBeTruthy();
}

const json = (route: Route, body: unknown, status = 200) => route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });

test.describe("version insights", () => {
  test.beforeEach(async ({ page }) => {
    await login(page);
  });

  test("Rewind draws the cover artist and remix cards, and version insights can be turned off one by one", async ({ page }) => {
    const prefs = await get<{ preferences: Record<string, unknown> }>(page, "/me/preferences");
    const snap = { id: "00000000-0000-7000-8000-000000000001", title: "Shooting Stars (DJ Test Remix)", artists: ["Other Band"], album: null, album_id: null, artwork_id: null, year: 2023 };
    const report = {
      version: 2,
      kind: "year",
      period: { key: "2023", start: null, end: null, first_day: "2023-01-01", last_day: "2023-12-31", days: 365, tz: "UTC" },
      totals: { listening_ms: 1_230_000, plays: 10, completed: 10, skips: 0, tracks: 5, artists: 3, albums: 3, active_days: 1 },
      available: true,
      cards: [
        { type: "version_mix", alternative_share: 0.756, basis: "listening_time", favorite_type: { slug: "nightcore", name: "Nightcore", plays: 3 } },
        { type: "favorite_cover_artist", artist: { id: "00000000-0000-7000-8000-000000000002", name: "Jane Doe", artwork_id: null }, plays: 3, covers: 2 },
        { type: "favorite_remix", track: snap, plays: 2, remixers: ["DJ Test"] },
        { type: "most_versions", composition_id: "c", title: "Shooting Stars", original_artist: "Bag Raiders", count: 5, played: 4, liked: 1 },
      ],
      personality: null,
      personality_hidden: false,
      hidden_cards: [],
      finalized: true,
      stored: true,
      generated_at: "2024-01-01T06:00:00Z",
    };
    await page.route(/\/api\/v1\/rewind\/2023(\?.*)?$/, (route) => json(route, report));
    await page.route(/\/api\/v1\/rewind\/2023\/playlists(\?.*)?$/, (route) => json(route, { items: [], frozen: true }));
    try {
      await page.goto("/rewind/2023");
      await page.getByTestId("rewind-show-all").click();
      const cards = page.getByTestId("rewind-card");
      await expect(cards).toHaveCount(4);
      await expect(cards.nth(0)).toContainText("76%");
      await expect(cards.nth(0)).toContainText("of your listening time went to covers");
      await expect(cards.nth(1)).toContainText("Jane Doe");
      await expect(cards.nth(1)).toContainText("3 plays of 2 covers they performed");
      await expect(cards.nth(2)).toContainText("remixed by DJ Test");
      await expect(cards.nth(3)).toContainText("you played or liked 5 versions of it");

      await page.goto("/rewind");
      const insights = page.getByTestId("rewind-version-insights");
      await expect(insights).toBeVisible();
      const remix = page.getByTestId("rewind-insight-favorite_remix");
      await expect(remix).toBeChecked();
      await remix.click();
      await expect(remix).not.toBeChecked();
      await expect
        .poll(async () => ((await get<{ preferences: { rewind?: { hidden_cards?: string[] } } }>(page, "/me/preferences")).preferences.rewind?.hidden_cards ?? []))
        .toEqual(["favorite_remix"]);
      const axe = await new AxeBuilder({ page }).include('[data-testid="rewind-settings"]').analyze();
      expect(axe.violations).toEqual([]);
    } finally {
      await put(page, "/me/preferences", prefs);
    }
  });

  test("lyrics sources can be reordered, and lrc.red needs a contact address before it can be turned on", async ({ page }) => {
    const before = await get<Record<string, unknown>>(page, "/settings/lyrics");
    try {
      await page.goto("/settings/lyrics");
      const order = page.getByTestId("lyrics-provider-order");
      await expect(order.locator("li").first()).toHaveAttribute("data-provider", "embedded");
      await order.getByRole("button", { name: "Move LRCLIB up" }).click();
      await order.getByRole("button", { name: "Move LRCLIB up" }).click();
      await expect(order.locator("li").first()).toHaveAttribute("data-provider", "lrclib");
      await expect(order.getByRole("button", { name: "Move LRCLIB up" })).toBeDisabled();

      await page.getByTestId("lyrics-lrcred-enabled").click();
      await page.getByRole("button", { name: "Save changes" }).click();
      await expect(page.getByText("lrc.red asks every app for a contact email address")).toBeVisible();
      await page.getByTestId("lyrics-lrcred-contact").fill("admin@example.org");
      await page.getByLabel("Only suggest them").check();
      await page.getByRole("button", { name: "Save changes" }).click();
      await expect
        .poll(async () => {
          const saved = await get<{ provider_order: string[]; lrcred_enabled: boolean; lrcred_contact: string | null; retimed_lyrics: string }>(page, "/settings/lyrics");
          return [saved.provider_order[0], saved.lrcred_enabled, saved.lrcred_contact, saved.retimed_lyrics];
        })
        .toEqual(["lrclib", true, "admin@example.org", "suggest"]);
      const axe = await new AxeBuilder({ page }).include("main").analyze();
      expect(axe.violations).toEqual([]);
    } finally {
      await put(page, "/settings/lyrics", before);
    }
  });

  test("version types can have folders of their own", async ({ page }) => {
    const before = await get<Record<string, unknown>>(page, "/settings/library");
    try {
      await page.goto("/settings/server?tab=library");
      const section = page.getByTestId("version-templates");
      await expect(section).toBeVisible();
      await section.getByRole("combobox", { name: "Version type to give a folder" }).click();
      await page.getByRole("option", { name: "Nightcore", exact: true }).click();
      await section.getByTestId("version-templates-add").click();
      const input = section.getByLabel("Nightcore", { exact: true });
      await expect(input).toHaveValue("{original_artist}/{version_type}/{title}");
      await expect(section).toContainText("Example: Original Artist/Nightcore/Title (Nightcore).flac");
      await input.fill("{nope}/{title}");
      await expect(section).toContainText("Unknown placeholder");
      await input.fill("{original_artist}/Nightcore/{title}");
      await page.getByRole("button", { name: "Save changes" }).click();
      await expect
        .poll(async () => (await get<{ version_templates?: Record<string, string> }>(page, "/settings/library")).version_templates)
        .toEqual({ nightcore: "{original_artist}/Nightcore/{title}" });
    } finally {
      await put(page, "/settings/library", before);
    }
  });
});
