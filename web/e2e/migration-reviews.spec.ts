import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page, type Route } from "@playwright/test";
import { login } from "./helpers";

/**
 * Phase 38 (Sonara Migration), the review queue end to end: every kind offers only what works for it, in its own
 * words, and its per-item choice sends what the server's resolution for that kind takes (values per field for a
 * metadata conflict, replacement rules from the smart playlist rule editor, one of the person's own playlists, the play
 * an imported one duplicates, an artist among same-named ones). Bulk actions skip what's decided one at a time. Axe at
 * desktop width and 360 px. The stack has no migration to review, so the `/api/v1/migration/reviews*` answers and the
 * person's playlists are mocked with page.route; the page, its words and the smart rule fields are real. Nothing is
 * written to the server.
 */

const TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"];
const AT = "2026-12-01T10:00:00Z";
const SOURCE = "0193a2b4-0000-7000-8000-0000000000b1";
const JOB = "0193a2b4-0000-7000-8000-0000000000c1";
const ID = {
  metadata: "0193a2b4-0000-7000-8000-00000000d101",
  smart: "0193a2b4-0000-7000-8000-00000000d102",
  playlist: "0193a2b4-0000-7000-8000-00000000d103",
  listen: "0193a2b4-0000-7000-8000-00000000d104",
  artist: "0193a2b4-0000-7000-8000-00000000d105",
  path: "0193a2b4-0000-7000-8000-00000000d106",
} as const;

async function noSeriousViolations(page: Page, include = "main") {
  await page.waitForTimeout(300);
  const result = await new AxeBuilder({ page }).withTags(TAGS).include(include).analyze();
  const blocking = result.violations.filter((v) => v.impact === "serious" || v.impact === "critical");
  expect(blocking.map((v) => `${v.id}: ${v.help}`)).toEqual([]);
}

function item(id: string, owner: string, over: Record<string, unknown>) {
  return { id, category: "library", state: "open", source_key: id, source_id: SOURCE, job_id: JOB, owner_id: owner, mapping_id: null, resolution: null, created_at: AT, resolved_at: null, ...over };
}

function items(owner: string) {
  return [
    item(ID.metadata, owner, {
      kind: "metadata_conflict",
      payload: { track_id: "t-1", title: "Old Song", fields: { title: { source: "New Song", current: "Old Song" }, year: { source: 2001, current: 1999 } } },
      actions: ["choose", "confirm", "skip", "defer"],
    }),
    item(ID.smart, owner, {
      kind: "unsupported_smart_rule",
      category: "smart_playlists",
      payload: { name: "Live", untranslated: ["comment contains live"], can_create_without: true, can_snapshot: true, translated_rules: { rules: { match: "all", rules: [{ field: "favorite", op: "eq", value: true }] }, sort: "added", sort_direction: "desc" } },
      actions: ["confirm", "choose", "keep_separate", "skip", "defer"],
    }),
    item(ID.playlist, owner, {
      kind: "playlist_conflict",
      category: "playlists",
      payload: { name: "Mix", existing_playlist_id: "p-mix", existing_name: "Mix", entries: 3 },
      actions: ["keep_separate", "choose", "skip", "defer"],
    }),
    item(ID.listen, owner, {
      kind: "ambiguous_listen",
      category: "history",
      payload: {
        event_id: "e-imported", title: "Northern Lights", artists: ["Aurora"], started_at: "2026-11-01T20:00:00Z", played_ms: 180000, source: "Last.fm",
        candidates: [{ event_id: "e-native", started_at: "2026-11-01T20:00:20Z", played_ms: 175000, duration_ms: 180000, source: null, native: true }],
      },
      actions: ["keep_separate", "choose", "dismiss"],
    }), // prettier-ignore
    item(ID.artist, owner, {
      kind: "ambiguous_artist",
      category: "favorites",
      payload: {
        name: "Nova", entity_type: "favorite",
        candidates: [
          { dest_type: "artist", dest_id: "a-1", title: "Nova", artists: [], detail: "12 recordings in the library · MusicBrainz 1234abcd" },
          { dest_type: "artist", dest_id: "a-2", title: "Nova", artists: [], detail: "1 recording in the library" },
        ],
      },
      actions: ["choose", "skip", "defer"],
    }), // prettier-ignore
    item(ID.path, owner, { kind: "unresolved_path", payload: { file: "music/a.flac", reason: "unmapped_folder" }, actions: ["retry", "skip", "defer"] }),
  ];
}

interface Sent {
  id: string;
  body: { action: string; data: Record<string, unknown> };
}

async function mockQueue(page: Page): Promise<Sent[]> {
  const me = (await (await page.request.get("/api/v1/auth/me")).json()) as { user: { id: string } };
  const queue = items(me.user.id);
  const sent: Sent[] = [];
  await page.route(/\/api\/v1\/migration\/reviews(\?[^/]*)?$/, (route: Route) => route.fulfill({ json: { items: queue, next_cursor: null } }));
  await page.route(/\/api\/v1\/migration\/reviews\/counts(\?.*)?$/, (route: Route) => route.fulfill({ json: { open: queue.length, deferred: 0, kinds: {} } }));
  await page.route(/\/api\/v1\/migration\/reviews\/[^/]+\/resolve$/, (route: Route) => {
    const id = route.request().url().split("/reviews/")[1].split("/")[0];
    const body = route.request().postDataJSON() as Sent["body"];
    sent.push({ id, body });
    const found = queue.find((i) => i.id === id);
    return route.fulfill({ json: { ...found, state: "resolved", resolution: body.action } });
  });
  await page.route(/\/api\/v1\/migration\/reviews\/resolve$/, (route: Route) => {
    const body = route.request().postDataJSON() as { ids: string[]; action: string };
    sent.push({ id: "bulk", body: { action: body.action, data: { ids: body.ids } } });
    return route.fulfill({ json: { resolved: 1, skipped: [{ id: ID.metadata, reason: "Decide this one on its own." }] } });
  });
  await page.route(/\/api\/v1\/playlists$/, (route: Route) =>
    route.request().method() === "GET"
      ? route.fulfill({ json: { folders: [], liked_count: 0, playlists: [{ id: "p-road", name: "Road trip", kind: "custom", is_owner: true, owner: { id: me.user.id }, entry_count: 4 }] } })
      : route.fallback(),
  );
  return sent;
}

async function openQueue(page: Page): Promise<boolean> {
  const response = await page.goto("/migration/reviews");
  return response?.status() !== 404;
}

function row(page: Page, kind: string) {
  return page.locator(`[data-testid="review-row"][data-kind="${kind}"]`);
}

async function decided(page: Page, sent: Sent[], id: string): Promise<Sent["body"]> {
  await expect.poll(() => sent.some((s) => s.id === id)).toBe(true);
  return (sent.find((s) => s.id === id) as Sent).body;
}

test.describe("Migration review queue", () => {
  test.beforeEach(async ({ page }) => {
    await login(page);
  });

  test("each kind decides what it should, through its own panel", async ({ page }) => {
    const sent = await mockQueue(page);
    test.skip(!(await openQueue(page)), "MX's review queue page isn't built in this tree");
    await expect(page.getByTestId("review-row")).toHaveCount(6);
    await noSeriousViolations(page, '[data-testid="migration-reviews"]');

    // a metadata conflict: a value per field, never a recording search
    const metadata = row(page, "metadata_conflict");
    await expect(metadata.getByText("Differs: Title, Year")).toBeVisible();
    await expect(metadata.getByRole("button", { name: "Find the recording" })).toHaveCount(0);
    await metadata.getByRole("button", { name: "Choose per field" }).click();
    await metadata.getByRole("radiogroup", { name: "Title" }).getByRole("radio", { name: /From the source/ }).click();
    await metadata.getByRole("radiogroup", { name: "Year" }).getByRole("radio", { name: /In Sonara/ }).click();
    await metadata.getByRole("button", { name: "Save these values" }).click();
    expect(await decided(page, sent, ID.metadata)).toEqual({ action: "choose", data: { fields: { title: "source", year: "current" } } });

    // a smart playlist: keep without the rules, as a snapshot, or new rules from the rule editor
    const smart = row(page, "unsupported_smart_rule");
    await expect(smart.getByRole("button", { name: "Keep without these rules" })).toBeVisible();
    await expect(smart.getByRole("button", { name: "Keep as a snapshot" })).toBeVisible();
    await smart.getByRole("button", { name: "Write new rules" }).click();
    await expect(smart.getByTestId("rule-condition")).toHaveCount(1);
    await noSeriousViolations(page, '[data-testid="migration-reviews"]');
    await smart.getByRole("button", { name: "Use these rules" }).click();
    const rules = await decided(page, sent, ID.smart);
    expect(rules.action).toBe("choose");
    expect(rules.data.rules).toEqual({ match: "all", rules: [{ field: "favorite", op: "eq", value: true }] });

    // a playlist that already exists: into one of the person's own playlists
    const playlist = row(page, "playlist_conflict");
    await expect(playlist.getByRole("button", { name: "Create it beside yours" })).toBeVisible();
    await playlist.getByRole("button", { name: "Add to one of your playlists" }).click();
    await playlist.getByRole("combobox", { name: "Playlist" }).click();
    await page.getByRole("option", { name: "Road trip" }).click();
    await playlist.getByRole("button", { name: "Save" }).click();
    expect(await decided(page, sent, ID.playlist)).toEqual({ action: "choose", data: { playlist_id: "p-road", mode: "merge" } });

    // an ambiguous play: the plays it could be, with time, length and origin
    const listen = row(page, "ambiguous_listen");
    await listen.getByRole("button", { name: "Compare the plays" }).click();
    await expect(listen.getByText(/Imported from Last\.fm/)).toBeVisible();
    await expect(listen.getByText(/Played in Sonara/)).toBeVisible();
    await listen.getByRole("radio").first().click();
    await listen.getByRole("button", { name: "Same play: merge them" }).click();
    expect(await decided(page, sent, ID.listen)).toEqual({ action: "choose", data: { event_id: "e-native" } });

    // same-named artists, told apart by what the library knows
    const artist = row(page, "ambiguous_artist");
    await artist.getByRole("button", { name: "Choose the artist" }).click();
    await artist.getByRole("radio", { name: /1 recording in the library/ }).click();
    await artist.getByRole("button", { name: "Use this artist" }).click();
    expect(await decided(page, sent, ID.artist)).toEqual({ action: "choose", data: { dest_type: "artist", dest_id: "a-2" } });

    // a file path: retry, or fix the source's path mappings
    const path = row(page, "unresolved_path");
    await expect(path.getByRole("button", { name: "Retry on the next run" })).toBeVisible();
    await expect(path.getByRole("link", { name: "Fix the source’s path mappings" })).toHaveAttribute("href", `/migration/sources/${SOURCE}`);
  });

  test("bulk actions offer only what every selected kind can do", async ({ page }) => {
    const sent = await mockQueue(page);
    test.skip(!(await openQueue(page)), "MX's review queue page isn't built in this tree");
    await row(page, "metadata_conflict").getByRole("checkbox").check();
    await row(page, "unsupported_smart_rule").getByRole("checkbox").check();
    const bar = page.getByRole("region", { name: "Decide the selected items" });
    // the source's values and a smart playlist without its rules are decided one at a time
    await expect(bar.getByRole("button", { name: "Confirm" })).toHaveCount(0);
    await bar.getByRole("button", { name: "Skip" }).click();
    await expect.poll(() => sent.some((s) => s.id === "bulk")).toBe(true);
    expect(sent.find((s) => s.id === "bulk")?.body).toEqual({ action: "skip", data: { ids: [ID.metadata, ID.smart] } });
    await expect(page.getByText(/Decide this one on its own\./)).toBeVisible();
  });

  test("works at phone width", async ({ page }) => {
    await page.setViewportSize({ width: 360, height: 760 });
    await mockQueue(page);
    test.skip(!(await openQueue(page)), "MX's review queue page isn't built in this tree");
    await expect(page.getByTestId("review-row")).toHaveCount(6);
    await row(page, "metadata_conflict").getByRole("button", { name: "Choose per field" }).click();
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    expect(overflow).toBeLessThanOrEqual(1);
    await noSeriousViolations(page, '[data-testid="migration-reviews"]');
  });
});
