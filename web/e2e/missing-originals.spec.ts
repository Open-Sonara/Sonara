import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";
import { login } from "./helpers";

/**
 * Phase 33: the missing originals collection (§48.12). The stack has no services to find originals on, so the
 * collection and its actions are mocked; the page, selection, bulk actions and the track page link are real.
 */

type Row = Record<string, unknown> & { track: Record<string, unknown>; status: string };

async function localTracks(page: Page, n: number): Promise<Record<string, unknown>[]> {
  const out = (await (await page.request.get(`/api/v1/tracks?limit=${n}&sort=title`)).json()) as { items: Record<string, unknown>[] };
  return out.items;
}

function row(track: Record<string, unknown>, n: number, over: Partial<Row> = {}): Row {
  return {
    track: { ...track, title: `Mock Version ${n} (Nightcore)` },
    version_types: ["nightcore"],
    relationship: "derived_from",
    status: "candidate",
    original_title: `Mock Version ${n}`,
    original_artist: "Original Band",
    identity: "credit",
    established: true,
    candidate: {
      id: `cand-${n}`,
      section: "original_recordings",
      seed: null,
      score: 0.92,
      confidence: 0.92,
      reasons: [
        { code: "original", text: "The original." },
        { code: "length", text: "Its length fits a nightcore edit (1.25x this version's)." },
      ],
      providers: ["deezer"],
      status: "new",
      related_track_id: track.id,
      local_track: null,
      wishlisted: false,
      recording: {
        id: `rec-${n}`,
        title: `Mock Version ${n}`,
        artists: ["Original Band"],
        album: "First Album",
        duration_ms: 200_000,
        release_year: 2009,
        explicit: false,
        artwork_url: null,
        preview_url: null,
        genres: [],
        links: [{ provider: "deezer", name: "Deezer", url: `https://www.deezer.com/track/${n}` }],
        local_track_id: null,
        can_find_video: false,
      },
    },
    confidence: 0.92,
    confirmed: false,
    availability: "unknown",
    wishlist: null,
    earliest: { recording_id: `rec-${n}`, title: `Mock Version ${n}`, artists: ["Original Band"], release_year: 2009, provider: "deezer", external_id: String(n), why: null },
    best_known: null,
    direct_source: null,
    evidence: {},
    last_searched_at: new Date().toISOString(),
    updated_at: new Date().toISOString(),
    ...over,
  };
}

const NO_COUNTS = { missing: 0, candidate: 0, wishlisted: 0, acquiring: 0, resolved: 0, ignored: 0, rejected: 0 };

test.describe("missing originals", () => {
  test("lists versions whose original is missing, with bulk wishlist, confirm and ignore", async ({ page }) => {
    await login(page);
    const tracks = await localTracks(page, 3);
    test.skip(tracks.length < 3, "needs three tracks in the library");
    const rows = tracks.map((t, i) => row(t, i + 1));
    const calls: { track_ids: string[]; action: string }[] = [];
    await page.route("**/api/v1/library/missing-originals?**", (route) => {
      const status = new URL(route.request().url()).searchParams.get("status") ?? "open";
      const shown = rows.filter((r) => (status === "open" ? !["ignored", "resolved"].includes(r.status) : status === "all" || r.status === status));
      const counts: Record<string, number> = { ...NO_COUNTS };
      for (const r of rows) counts[r.status] += 1;
      return route.fulfill({ json: { items: shown, total: shown.length, counts, limit: 50, offset: 0 } });
    });
    await page.route("**/api/v1/library/missing-originals/actions", async (route) => {
      const body = route.request().postDataJSON() as { track_ids: string[]; action: string };
      calls.push(body);
      const next = ({ wishlist: "wishlisted", confirm: "candidate", ignore: "ignored" } as Record<string, string>)[body.action] ?? "candidate";
      for (const r of rows) {
        if (!body.track_ids.includes(String(r.track.id))) continue;
        r.status = next;
        if (body.action === "confirm") r.confirmed = true;
        if (body.action === "wishlist") r.wishlist = { id: `w-${r.track.id}`, status: "interested", origin: "original", message: null };
      }
      return route.fulfill({ json: { items: body.track_ids.map((id) => ({ track_id: id, ok: true, status: next, message: null })) } });
    });

    await page.goto("/library/missing-originals");
    const list = page.getByTestId("missing-originals-list");
    await expect(list.getByTestId("missing-original")).toHaveCount(3);
    const first = list.getByTestId("missing-original").first();
    for (const label of ["Performing artist", "Original artist", "Relationship", "Match confidence", "Original candidate", "Source availability", "Acquisition status"]) {
      await expect(first.getByText(label, { exact: true })).toBeVisible();
    }
    await expect(first.getByText("92% confident")).toBeVisible();
    await expect(first.getByText("Made from the original")).toBeVisible();
    await expect(first.getByText("Earliest known: Mock Version 1 by Original Band (2009)")).toBeVisible();

    // Bulk wishlist: select two rows.
    await page.getByRole("checkbox", { name: "Select Mock Version 1 (Nightcore)" }).check();
    await page.getByRole("checkbox", { name: "Select Mock Version 2 (Nightcore)" }).check();
    const bulk = page.getByTestId("missing-bulk");
    await expect(bulk.getByText("2 selected")).toBeVisible();
    await bulk.getByRole("button", { name: "Add to wishlist" }).click();
    await expect(page.getByText("2 added to your wishlist.")).toBeVisible();
    expect(calls.at(-1)).toEqual({ track_ids: [String(tracks[0].id), String(tracks[1].id)], action: "wishlist" });
    await expect(list.getByTestId("missing-original").first().getByText("Interested")).toBeVisible();

    // Confirm one from its row.
    await list.getByTestId("missing-original").first().getByRole("button", { name: "Confirm original" }).click();
    await expect(list.getByTestId("missing-original").first().getByText("Confirmed by a person")).toBeVisible();
    expect(calls.at(-1)?.action).toBe("confirm");

    // Bulk ignore: select all, ignore; they leave the open list.
    await page.getByRole("checkbox", { name: "Select all on this page" }).check();
    await bulk.getByRole("button", { name: "Ignore" }).click();
    await expect(page.getByText("3 ignored.")).toBeVisible();
    await expect(page.getByText("No missing originals")).toBeVisible();
    await page.getByRole("combobox", { name: "Show" }).click();
    await page.getByRole("option", { name: /Ignored \(3\)/ }).click();
    await expect(list.getByTestId("missing-original")).toHaveCount(3);
    await expect(list.getByRole("button", { name: "Look for it again" }).first()).toBeVisible();

    const blocking = (await new AxeBuilder({ page }).include('[data-testid="missing-originals"]').withTags(["wcag2a", "wcag2aa", "wcag21aa", "wcag22aa"]).analyze()).violations.filter((v) => v.impact === "serious" || v.impact === "critical");
    expect(blocking).toEqual([]);
  });

  test("a track page finds other versions on services on request", async ({ page }) => {
    await login(page);
    const [track] = await localTracks(page, 1);
    test.skip(!track, "needs a track in the library");
    const found: Record<string, unknown> = { ...(row(track, 9).candidate as Record<string, unknown>), id: "v9", section: "alternative_versions", seed: "nightcore" };
    found.recording = { ...(found.recording as Record<string, unknown>), title: "Nightcore - Mock Song [Original Band]" };
    await page.route(`**/api/v1/tracks/${track.id}/versions/external`, (route) => route.fulfill({ json: { items: [] } }));
    await page.route(`**/api/v1/tracks/${track.id}/versions/search`, (route) => route.fulfill({ json: { items: [found] } }));
    await page.goto(`/tracks/${track.id}`);
    const section = page.getByTestId("external-versions");
    await expect(section).toContainText("None found yet.");
    await section.getByTestId("find-versions").click();
    await expect(section).toContainText("Nightcore - Mock Song [Original Band]");
    await expect(page.getByText("Found 1 version on your services.")).toBeVisible();
  });

  test("fits a phone screen without sideways scrolling", async ({ page }) => {
    await page.setViewportSize({ width: 360, height: 780 });
    await login(page);
    const tracks = await localTracks(page, 1);
    test.skip(tracks.length < 1, "needs a track in the library");
    await page.route("**/api/v1/library/missing-originals?**", (route) => route.fulfill({ json: { items: [row(tracks[0], 1)], total: 1, counts: { ...NO_COUNTS, candidate: 1 }, limit: 50, offset: 0 } }));
    await page.goto("/library/missing-originals");
    await expect(page.getByTestId("missing-original")).toHaveCount(1);
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    expect(overflow).toBeLessThanOrEqual(1);
  });
});
