import { expect, test, type Page } from "@playwright/test";
import { login, unique } from "./helpers";

/**
 * Phase 18: recording versions. Two smoke tracks by the same artist become "X" and "X (Nightcore)"; detection,
 * review, hand-made links, credits, the song page, browsing and the preferences are exercised. Titles, links,
 * songs, credits, preferences and types are put back afterwards.
 */

interface Track {
  id: string;
  title: string;
  artists: { id: string; name: string }[];
}

interface Rel {
  id: string;
  origin: string;
}

interface Versions {
  credits: { name: string; role: string; artist_id: string | null }[];
  credits_locked: boolean;
  compositions: Rel[];
  derived_from: { relationship: Rel }[];
  derivatives: { relationship: Rel }[];
}

async function csrf(page: Page): Promise<string> {
  return (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "";
}

async function json<T>(page: Page, path: string): Promise<T> {
  return (await (await page.request.get(path)).json()) as T;
}

/** Two tracks by the same first artist with plain titles: the original and the one to retitle. */
async function pair(page: Page): Promise<[Track, Track] | null> {
  const { items } = await json<{ items: Track[] }>(page, "/api/v1/tracks?limit=200&sort=title");
  const byArtist = new Map<string, Track[]>();
  for (const t of items) {
    if (!t.artists[0] || /[()[\]]/.test(t.title)) continue;
    byArtist.set(t.artists[0].id, [...(byArtist.get(t.artists[0].id) ?? []), t]);
  }
  const group = [...byArtist.values()].find((g) => g.length >= 2);
  return group ? [group[0], group[1]] : null;
}

test.describe("versions", () => {
  test("a nightcore edit: detection, review, links, credits, the song page and browsing", async ({ page }) => {
    test.setTimeout(150_000);
    await login(page);
    const found = await pair(page);
    test.skip(!found, "needs two tracks by one artist");
    const [original, edit] = found!;
    const nightcore = `${original.title} (Nightcore)`;
    const headers = { "X-CSRF-Token": await csrf(page) };
    const songsBefore = (await json<{ items: { id: string }[] }>(page, "/api/v1/compositions?limit=100")).items.map((c) => c.id);
    const editBefore = await json<Versions>(page, `/api/v1/tracks/${edit.id}/versions`);
    let changeSet: string | null = null;
    try {
      const renamed = await page.request.patch(`/api/v1/tracks/${edit.id}`, { data: { title: nightcore }, headers });
      expect(renamed.ok()).toBeTruthy();
      changeSet = ((await renamed.json()) as { change_set_id: string }).change_set_id;

      // 1. The edit's page: detecting reads the title, so it's a nightcore edit of the original, suggested with evidence.
      await page.goto(`/tracks/${edit.id}`);
      await expect(page.getByRole("heading", { level: 1, name: nightcore })).toBeVisible();
      await page.getByRole("button", { name: "Detect again" }).click();
      const panel = page.getByTestId("track-versions");
      await expect(panel.getByTestId("version-badges")).toContainText("Nightcore");
      await expect(panel.getByTestId("original-card")).toContainText(original.title);
      await expect(panel.getByRole("list", { name: "Derived from" })).toContainText(/Suggested.*Same artist/);
      // The types dialog shows the confirmed type (and changes nothing when cancelled).
      await panel.getByRole("button", { name: "Edit version types" }).click();
      await expect(page.getByTestId("version-types-dialog").getByRole("checkbox", { name: "Nightcore" })).toHaveAttribute("aria-checked", "true");
      await page.getByTestId("version-types-dialog").getByRole("button", { name: "Cancel" }).click();

      // 2. Review: confirm the song link in bulk and the derivation on its own.
      await page.goto("/library/version-review");
      const rows = page.getByTestId("review-relationship").filter({ hasText: nightcore });
      await expect(rows).toHaveCount(2);
      await expect(rows.first()).toContainText("Same artist");
      await rows.filter({ hasText: "performs" }).getByRole("checkbox").click();
      await page.getByRole("button", { name: "Confirm selected" }).click();
      await expect(rows).toHaveCount(1);
      await rows.filter({ hasText: "was made from" }).getByRole("button", { name: "Confirm", exact: true }).click();
      await expect(rows).toHaveCount(0);

      // 3. The original lists the edit as another version; compare them side by side.
      await page.goto(`/tracks/${original.id}`);
      const other = page.getByTestId("other-version").filter({ hasText: nightcore });
      await expect(other).toContainText("Nightcore");
      await expect(page.getByRole("list", { name: "Derivatives" })).toContainText("Confirmed");
      await other.getByRole("button", { name: `Compare ${nightcore} with this recording` }).click();
      const compare = page.getByTestId("compare-dialog");
      const versionRow = compare.getByRole("row", { name: /^Version/ });
      await expect(versionRow).toContainText("Original");
      await expect(versionRow).toContainText("Nightcore");
      await compare.getByRole("button", { name: "Play B" }).click();
      await expect(page.getByTestId("player-bar")).toContainText(nightcore);
      const pause = page.getByTestId("player-bar").getByRole("button", { name: "Pause" });
      if (await pause.isVisible()) await pause.click();
      await page.keyboard.press("Escape");

      // 4. A derivation loop is refused with the server's reason.
      await page.getByRole("button", { name: "Derived from…", exact: true }).click();
      const linkDialog = page.getByTestId("version-link-dialog");
      await linkDialog.getByLabel("Search tracks").fill(original.title);
      await linkDialog.getByRole("button", { name: `Derived from ${nightcore}`, exact: true }).click();
      await expect(linkDialog.getByRole("alert")).toContainText("already derived from this one");
      await page.keyboard.press("Escape");

      // 5. On the edit: link it by hand (the link becomes a person's), then remove it.
      await page.goto(`/tracks/${edit.id}`);
      const derived = page.getByRole("list", { name: "Derived from" });
      await expect(derived.getByRole("button", { name: "Not related" })).toBeVisible();
      await page.getByRole("button", { name: "Derived from…", exact: true }).click();
      await linkDialog.getByLabel("Search tracks").fill(original.title);
      await linkDialog.getByRole("button", { name: `Derived from ${original.title}`, exact: true }).click();
      await expect(linkDialog).toHaveCount(0);
      await expect(derived.getByRole("button", { name: "Remove link" })).toBeVisible();
      await derived.getByRole("button", { name: "Remove link" }).click();
      await expect(derived).toHaveCount(0);

      // 6. Credits: saving locks them; unlocking hands them back to detection.
      await page.getByRole("button", { name: "Edit credits" }).click();
      const creditsDialog = page.getByTestId("credits-dialog");
      await creditsDialog.getByRole("button", { name: "Add credit" }).click();
      await creditsDialog.getByLabel("Role").last().click();
      await page.getByRole("option", { name: "Remixer" }).click();
      await creditsDialog.getByLabel("Name").last().fill("E2E Remixer");
      await creditsDialog.getByRole("button", { name: "Save credits" }).click();
      await expect(page.getByTestId("credits")).toContainText("Remixer: E2E Remixer");
      await expect(page.getByTestId("credits-locked")).toBeVisible();
      await page.getByRole("button", { name: "Unlock" }).click();
      await expect(page.getByTestId("credits-locked")).toHaveCount(0);

      // 7. The song page: both recordings, the original first; editing, then deleting it (the recordings stay).
      await page.getByRole("list", { name: "Compositions" }).getByRole("link").first().click();
      await expect(page).toHaveURL(/\/compositions\//);
      await expect(page.getByRole("heading", { level: 1, name: original.title })).toBeVisible();
      const recordings = page.getByTestId("composition-recordings").getByRole("listitem");
      await expect(recordings).toHaveCount(2);
      await expect(recordings.first()).toContainText("Original");
      await expect(recordings.filter({ hasText: nightcore })).toContainText("Nightcore");
      await expect(page.getByTestId("composition-page")).toContainText("2 recordings");
      await page.getByRole("button", { name: "Edit", exact: true }).click();
      const editor = page.getByTestId("composition-edit");
      await editor.getByLabel("Notes").fill("Made by the e2e run.");
      await editor.getByRole("button", { name: "Save" }).click();
      await expect(page.getByTestId("composition-page")).toContainText("Made by the e2e run.");
      await page.getByRole("button", { name: "Delete", exact: true }).click();
      await page.getByRole("alertdialog").getByRole("button", { name: "Delete composition" }).click();
      await expect(page).toHaveURL(/\/versions$/);

      // 8. Browsing by version type.
      await page.getByTestId("version-type-card").filter({ hasText: "Nightcore" }).click();
      await expect(page).toHaveURL(/\/versions\/nightcore$/);
      await expect(page.getByTestId("version-type-tracks").getByTestId("track-row").filter({ hasText: nightcore })).toBeVisible();
      await expect(page.getByTestId("version-type-chips").getByRole("link", { name: "Nightcore" })).toHaveAttribute("aria-current", "page");
    } finally {
      for (const c of (await json<{ items: { id: string }[] }>(page, "/api/v1/compositions?limit=100")).items) {
        if (!songsBefore.includes(c.id)) await page.request.delete(`/api/v1/compositions/${c.id}`, { headers });
      }
      for (const id of [original.id, edit.id]) {
        const v = await json<Versions>(page, `/api/v1/tracks/${id}/versions`);
        for (const r of [...v.compositions, ...v.derived_from.map((d) => d.relationship), ...v.derivatives.map((d) => d.relationship)]) {
          if (r.origin === "user") await page.request.delete(`/api/v1/relationships/${r.id}`, { headers });
        }
      }
      await page.request.put(`/api/v1/tracks/${edit.id}/credits`, { data: { credits: editBefore.credits }, headers });
      if (!editBefore.credits_locked) await page.request.delete(`/api/v1/tracks/${edit.id}/credits/lock`, { headers });
      if (changeSet) await page.request.post(`/api/v1/metadata/changes/${changeSet}/undo`, { headers });
      // With the old title back, detecting again drops what the title suggested.
      await page.request.post(`/api/v1/tracks/${edit.id}/versions/detect`, { headers });
      expect((await json<{ title: string }>(page, `/api/v1/tracks/${edit.id}`)).title).toBe(edit.title);
    }
  });

  test("version preferences, detection settings and custom types", async ({ page }) => {
    await login(page);
    const headers = { "X-CSRF-Token": await csrf(page) };
    const prefsBefore = await json<Record<string, unknown>>(page, "/api/v1/me/version-preferences");
    const typesBefore = (await json<{ items: { slug: string }[] }>(page, "/api/v1/version-types")).items.map((t) => t.slug);
    try {
      await page.goto("/settings/playback");
      const form = page.getByTestId("version-preferences");
      await form.getByLabel("When a song has several versions").click();
      await page.getByRole("option", { name: "Prefer the types I choose" }).click();
      await form.getByRole("button", { name: "Save", exact: true }).click();
      await expect(form).toContainText("Choose at least one type to prefer.");
      await form.getByLabel("Add a preferred type").click();
      await page.getByRole("option", { name: "Live performance", exact: true }).click();
      await form.getByRole("checkbox", { name: "Live performance", exact: true }).click();
      await form.getByRole("button", { name: "Save", exact: true }).click();
      await expect(form).toContainText("A type can’t be both preferred and excluded.");
      await form.getByRole("checkbox", { name: "Live performance", exact: true }).click();
      await form.getByRole("checkbox", { name: "Nightcore", exact: true }).click();
      await form.getByRole("switch", { name: "Keep versions of the same song apart when shuffling" }).click();
      await form.getByRole("button", { name: "Save", exact: true }).click();
      await expect(page.getByText("Version preferences saved.")).toBeVisible();
      const saved = await json<{ mode: string; preferred_types: string[]; excluded_types: string[]; separate_versions: boolean }>(page, "/api/v1/me/version-preferences");
      expect(saved).toMatchObject({ mode: "prefer_types", preferred_types: ["live"], excluded_types: ["nightcore"], separate_versions: true });

      // Detection settings: the suggestion floor must stay below automatic confirmation.
      await page.goto("/settings/versions");
      const settings = page.getByTestId("versions-settings");
      await settings.getByLabel("Suggest links from").fill("0.95");
      await page.getByRole("button", { name: "Save changes" }).click();
      await expect(settings).toContainText("Must be below the automatic confirmation score.");
      await page.getByRole("button", { name: "Discard changes" }).click();

      // Custom types: create, hide from browsing, delete. Built-in types can't be deleted.
      const admin = page.getByTestId("version-types-admin");
      await expect(admin.getByRole("button", { name: "Delete Nightcore" })).toHaveCount(0);
      const name = unique("E2E type");
      await page.getByLabel("New type").fill(name);
      await page.getByRole("button", { name: "Add type" }).click();
      const row = admin.getByRole("listitem").filter({ hasText: name });
      await expect(row).toBeVisible();
      await row.getByRole("button", { name: `Hide ${name} from browsing` }).click();
      await expect(row.getByRole("button", { name: `Show ${name} when browsing` })).toBeVisible();
      await row.getByRole("button", { name: `Delete ${name}` }).click();
      await page.getByRole("alertdialog").getByRole("button", { name: "Delete type" }).click();
      await expect(row).toHaveCount(0);
    } finally {
      await page.request.put("/api/v1/me/version-preferences", { data: prefsBefore, headers });
      for (const t of (await json<{ items: { slug: string; builtin: boolean }[] }>(page, "/api/v1/version-types")).items) {
        if (!t.builtin && !typesBefore.includes(t.slug)) await page.request.delete(`/api/v1/version-types/${t.slug}`, { headers });
      }
    }
  });
});
