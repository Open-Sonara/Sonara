import { expect, test, type Page } from "@playwright/test";
import { login, unique } from "./helpers";

/**
 * Phase 33: version matching. Keywords for custom types, where a recording came from (source title), what Sonara
 * measured between two recordings and genre suggestions. Sound comparisons and suggestions need audio the smoke library
 * doesn't have, so those payloads are added with page.route; the source title is edited for real and put back.
 */

interface Track {
  id: string;
  title: string;
  artists: { id: string; name: string }[];
}

async function csrf(page: Page): Promise<string> {
  return (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "";
}

async function json<T>(page: Page, path: string): Promise<T> {
  return (await (await page.request.get(path)).json()) as T;
}

test.describe("version matching", () => {
  test("custom types find themselves in titles by keywords", async ({ page }) => {
    await login(page);
    const headers = { "X-CSRF-Token": await csrf(page) };
    const before = (await json<{ items: { slug: string }[] }>(page, "/api/v1/version-types")).items.map((t) => t.slug);
    try {
      await page.goto("/settings/versions");
      const name = unique("E2E wave");
      await page.getByLabel("New type").fill(name);
      await page.getByLabel("Keywords (optional)").fill("vaporwave, slushwave, Vaporwave");
      await page.getByRole("button", { name: "Add type" }).click();
      const row = page.getByTestId("version-types-admin").getByRole("listitem").filter({ hasText: name });
      await expect(row.getByRole("button", { name: `Keywords of ${name}` })).toHaveText("Keywords: vaporwave, slushwave");
      // Keywords are plain words: anything else is refused with the server's reason.
      await row.getByRole("button", { name: `Keywords of ${name}` }).click();
      await row.getByLabel("Keywords, separated by commas").fill("(a+)+$");
      await row.getByRole("button", { name: "Save keywords" }).click();
      await expect(page.getByText(/use letters, numbers, spaces/)).toBeVisible();
      await row.getByRole("button", { name: `Keywords of ${name}` }).click();
      await row.getByLabel("Keywords, separated by commas").fill("chillwave");
      await row.getByRole("button", { name: "Save keywords" }).click();
      await expect(row.getByRole("button", { name: `Keywords of ${name}` })).toHaveText("Keywords: chillwave");
      // Built-in types have their own patterns: no keywords to edit.
      const nightcore = page.getByTestId("version-types-admin").getByRole("listitem").filter({ hasText: /^Nightcore/ });
      await expect(nightcore.getByRole("button", { name: /^Keywords of/ })).toHaveCount(0);
    } finally {
      for (const t of (await json<{ items: { slug: string; builtin: boolean }[] }>(page, "/api/v1/version-types")).items) {
        if (!t.builtin && !before.includes(t.slug)) await page.request.delete(`/api/v1/version-types/${t.slug}`, { headers });
      }
    }
  });

  test("where a recording came from, what was measured and genres to check", async ({ page }) => {
    test.setTimeout(90_000);
    await login(page);
    const headers = { "X-CSRF-Token": await csrf(page) };
    const { items } = await json<{ items: Track[] }>(page, "/api/v1/tracks?limit=20&sort=title");
    test.skip(items.length < 2, "needs two tracks");
    const [track, other] = items;
    const before = await json<{ source_title: string | null; source_description: string | null }>(page, `/api/v1/tracks/${track.id}/versions`);
    const genre = (await json<{ items: { id: string; name: string }[] }>(page, "/api/v1/genres")).items[0];
    let accepted = false;
    // The smoke library has no sound comparisons or suggestions: add them to the real payload.
    await page.route(`**/api/v1/tracks/${track.id}/versions`, async (route) => {
      const response = await route.fetch();
      const body = (await response.json()) as Record<string, unknown>;
      body.types = [{ slug: "nightcore", status: "suggested", origin: "audio", confidence: 0.65, evidence: "Compared by sound", sources: [{ origin: "audio", confidence: 0.65, evidence: `Compared by sound with “${other.title}”` }, { origin: "provider", confidence: 0.45, evidence: "Last.fm tag: nightcore" }] }];
      body.genre_suggestions = accepted || !genre ? [] : [{ id: genre.id, name: genre.name, slug: "x", reason: "original_recording", confidence: 0.4, evidence: `Genre of the original recording “${other.title}”` }];
      body.other_versions = [{ track: other, types: [], relation: "original", status: "suggested", relationship_id: null, confidence: 0.9, similarity: [{ method: "fp_adjusted", score: 0.91, details: { transform: "resample", ratio: 1.25, match: true }, computed_at: new Date().toISOString() }] }];
      await route.fulfill({ response, json: body });
    });
    await page.route(`**/api/v1/tracks/${track.id}/versions/compare**`, (route) =>
      route.fulfill({ json: { track_id: track.id, other_id: other.id, similarity: [{ method: "fp_adjusted", score: 0.91, details: { transform: "resample", ratio: 1.25, match: true }, computed_at: new Date().toISOString() }], relationships: [] } }),
    );
    if (genre) {
      await page.route(`**/api/v1/tracks/${track.id}/genre-suggestions/${genre.id}`, async (route) => {
        expect(route.request().postDataJSON()).toEqual({ status: "accepted" });
        accepted = true;
        await route.fulfill({ json: {} });
      });
    }
    try {
      await page.goto(`/tracks/${track.id}`);
      const panel = page.getByTestId("track-versions");
      // Every source behind a version type, in plain words.
      await panel.getByTestId("version-sources").getByText("How these were found").click();
      await expect(panel.getByTestId("version-sources")).toContainText(`The audio: Compared by sound with “${other.title}” · 65%; Last.fm tag: nightcore · 45%`);
      // What was measured, on the other version and in the compare dialog.
      await expect(panel.getByTestId("other-version").first()).toContainText("Compared by sound after undoing a change (25% faster, pitch moved with it): matches, 91%");
      await panel.getByRole("button", { name: `Compare ${other.title} with this recording` }).click();
      await expect(page.getByTestId("compare-measured")).toContainText("matches, 91%");
      await page.keyboard.press("Escape");

      // Genres to check: adding one asks the server, then the list empties.
      if (genre) {
        const suggestions = panel.getByTestId("genre-suggestions");
        await expect(suggestions).toContainText(genre.name);
        await suggestions.getByRole("button", { name: `Add ${genre.name} to the genres` }).click();
        await expect(suggestions).toHaveCount(0);
      }

      // The source title: edited for real, shown, and put back afterwards.
      const source = panel.getByTestId("version-source");
      await source.getByRole("button", { name: "Edit" }).click();
      const dialog = page.getByTestId("source-dialog");
      await dialog.getByLabel("Source title (optional)").fill(`${track.title} (Nightcore) [HD]`);
      await dialog.getByRole("button", { name: "Save source" }).click();
      await expect(dialog).toHaveCount(0);
      await expect(source).toContainText(`${track.title} (Nightcore) [HD]`);
    } finally {
      await page.unrouteAll({ behavior: "ignoreErrors" });
      await page.request.put(`/api/v1/tracks/${track.id}/source`, { data: { source_title: before.source_title, source_description: before.source_description }, headers });
      await page.request.post(`/api/v1/tracks/${track.id}/versions/detect`, { headers });
    }
  });
});
