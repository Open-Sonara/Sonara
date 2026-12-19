import { readFileSync } from "node:fs";
import { randomUUID } from "node:crypto";
import { expect, test, type Page } from "@playwright/test";
import { deleteUserAccount, findAlbum, login, unique } from "./helpers";

interface Track {
  id: string;
  title: string;
  duration_ms: number;
}

async function csrf(page: Page): Promise<string> {
  return (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "";
}

test.describe("listening statistics, Rewind and personal data", () => {
  test("seeded plays show up in order, Rewind draws a share card without the host, the export is JSON, and deleting 24 hours empties it", async ({ page, browser, baseURL }) => {
    await login(page);
    const adminHeaders = { "X-CSRF-Token": await csrf(page) };
    const album = await findAlbum(page.request, 3);
    test.skip(!album, "Needs an album with three tracks. Set E2E_LIBRARY_PATH when running the setup project.");
    const tracks = ((await (await page.request.get(`/api/v1/tracks?album_id=${album!.id}&sort=title&limit=100`)).json()) as { items: Track[] }).items.slice(0, 3);
    const roles = ((await (await page.request.get("/api/v1/roles")).json()) as { items: { code: string; permissions: string[] }[] }).items;
    const role = roles.find((r) => r.code === "user" && r.permissions.includes("library.stream")) ?? roles.find((r) => r.permissions.includes("library.stream") && !r.permissions.includes("users.manage"));
    test.skip(!role, "Needs a non-admin role that can stream.");

    // A fresh listener, so the numbers are exactly what this test seeds.
    const username = unique("stats");
    const password = "e2e statistics passphrase";
    const created = await page.request.post("/api/v1/users", { data: { username, password, display_name: "Stats Listener", roles: [role!.code] }, headers: adminHeaders });
    expect(created.ok(), await created.text()).toBeTruthy();
    const listener = (await created.json()) as { id: string };
    const context = await browser.newContext({ baseURL, viewport: { width: 1280, height: 900 }, acceptDownloads: true });
    // Record every string drawn on a canvas, to check the share card never draws the server's address.
    await context.addInitScript(() => {
      const drawn: string[] = [];
      (window as unknown as { __drawn: string[] }).__drawn = drawn;
      const original = CanvasRenderingContext2D.prototype.fillText;
      CanvasRenderingContext2D.prototype.fillText = function (text: string, ...rest: [number, number, number?]) {
        drawn.push(String(text));
        return original.call(this, text, ...rest);
      };
    });
    const p = await context.newPage();

    try {
      await login(p, username, password);
      const headers = { "X-CSRF-Token": await csrf(p) };
      // Plays within the last day: the first track 3 times, the second twice, the third once.
      const now = Date.now();
      let offset = 0;
      for (const [track, count] of [
        [tracks[0], 3],
        [tracks[1], 2],
        [tracks[2], 1],
      ] as const) {
        for (let i = 0; i < count; i++) {
          offset += 5;
          const started = new Date(now - (180 - offset) * 60_000).toISOString();
          const res = await p.request.post("/api/v1/playback/events", {
            data: { client_event_id: randomUUID(), track_id: track.id, started_at: started, played_ms: track.duration_ms, final: true },
            headers,
          });
          expect(res.ok(), await res.text()).toBeTruthy();
          expect(((await res.json()) as { counted: boolean }).counted).toBe(true);
        }
      }

      // Statistics for the last 7 days: Insights' overview has its place since Phase 43, and an old address keeps its period.
      await p.goto("/stats?period=7d");
      await expect(p).toHaveURL(/\/insights\?period=last_7$/);
      await expect(p.getByTestId("insights-total-plays").locator("dd").first()).toHaveText("6");
      const topTracks = p.getByTestId("top-tracks").getByTestId("track-row");
      await expect(topTracks).toHaveCount(3);
      const order = await topTracks.evaluateAll((rows) => rows.map((r) => (r.getAttribute("aria-label") ?? "").split(" by ")[0]));
      expect(order).toEqual(tracks.map((t) => t.title));
      await expect(p.getByTestId("insights-over-time")).toBeVisible();

      // Rewind (which replaced Wrapped) for this year tells the story, and the share card downloads as a PNG without the host.
      const year = new Date().getFullYear();
      await p.goto(`/rewind/${year}`);
      await expect(p.getByTestId("rewind-story")).toBeVisible();
      await p.getByTestId("rewind-show-all").click();
      await expect(p.getByTestId("rewind-story-all")).toContainText(tracks[0].title);
      await expect.poll(() => p.evaluate(() => (window as unknown as { __drawn: string[] }).__drawn.includes("Sonara"))).toBe(true);
      const download = p.waitForEvent("download");
      await p.getByTestId("rewind-share-download").click();
      const file = await download;
      expect(file.suggestedFilename()).toBe(`sonara-rewind-${year}-story.png`);
      const bytes = readFileSync((await file.path())!);
      expect(bytes.subarray(0, 8).toString("hex")).toBe("89504e470d0a1a0a");
      const drawn = await p.evaluate(() => (window as unknown as { __drawn: string[] }).__drawn);
      expect(drawn).toContain("Sonara");
      const host = new URL(baseURL!).host;
      expect(drawn.join(" ")).not.toContain(host);
      expect(drawn.join(" ")).not.toMatch(/https?:\/\/|localhost/);
      // The display name only appears when the listener asks for it, and the username never does.
      expect(drawn.join(" ")).not.toContain("Stats Listener");
      expect(drawn.join(" ")).not.toContain(username);

      // Download my data.
      await p.goto("/settings/privacy");
      const exported = p.waitForEvent("download");
      await p.getByTestId("download-my-data").click();
      const json = JSON.parse(readFileSync((await (await exported).path())!, "utf8")) as { format?: string };
      expect(json.format).toBe("sonara-user-export");

      // Delete the last 24 hours: the statistics are empty again.
      await p.getByTestId("delete-history").click();
      await p.getByRole("alertdialog").getByRole("button", { name: "Delete history" }).click();
      await expect(p.getByText("Plays from the last 24 hours deleted")).toBeVisible();
      await p.goto("/stats?period=7d");
      await expect(p.getByText("Nothing played yet")).toBeVisible();
    } finally {
      await context.close();
      await deleteUserAccount(page.request, listener.id, adminHeaders);
    }
  });
});
