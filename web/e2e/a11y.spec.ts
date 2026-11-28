import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page, type TestInfo } from "@playwright/test";
import { findAlbum, login, unique } from "./helpers";

/**
 * Automated accessibility checks (axe-core, WCAG 2.0–2.2 A/AA rules) on the main pages, dialogs and
 * player surfaces, at desktop and phone widths, in the light and dark themes. Serious and critical
 * findings fail the run; everything is attached to the report.
 */

const TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"];

interface Finding {
  page: string;
  id: string;
  impact: string | null | undefined;
  help: string;
  nodes: string[];
}

async function csrf(page: Page): Promise<string> {
  return (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "";
}

async function audit(page: Page, name: string, findings: Finding[], include?: string) {
  // Let entrance animations and toasts settle so colours are final.
  await page.waitForTimeout(400);
  let builder = new AxeBuilder({ page }).withTags(TAGS);
  if (include) builder = builder.include(include);
  const result = await builder.analyze();
  for (const v of result.violations) {
    findings.push({ page: name, id: v.id, impact: v.impact, help: v.help, nodes: v.nodes.slice(0, 5).map((n) => n.target.join(" ")) });
  }
}

async function report(testInfo: TestInfo, findings: Finding[]) {
  await testInfo.attach("axe-findings.json", { body: JSON.stringify(findings, null, 2), contentType: "application/json" });
  const blocking = findings.filter((f) => f.impact === "serious" || f.impact === "critical");
  expect(blocking, blocking.map((f) => `${f.page}: ${f.id} (${f.impact}) ${f.help} → ${f.nodes.join(" | ")}`).join("\n")).toEqual([]);
}

for (const theme of ["dark", "light"] as const) {
  for (const width of [1280, 360] as const) {
    test.describe(`accessibility · ${theme} · ${width}px`, () => {
      test.use({ viewport: { width, height: width === 360 ? 780 : 900 }, colorScheme: theme });

      test("pages, dialogs and the player have no serious or critical axe findings", async ({ page, browser, baseURL }, testInfo) => {
        test.setTimeout(240_000);
        const findings: Finding[] = [];
        const mobile = width === 360;

        // Signed out: the sign-in page.
        const visitor = await browser.newContext({ baseURL, viewport: { width, height: 800 }, colorScheme: theme });
        const v = await visitor.newPage();
        await v.goto("/login");
        await expect(v.getByRole("button", { name: "Sign in" })).toBeVisible();
        await audit(v, "sign-in", findings);
        await visitor.close();

        await login(page);
        const headers = { "X-CSRF-Token": await csrf(page) };
        const prefs = await (await page.request.get("/api/v1/me/preferences")).json();
        await page.request.put("/api/v1/me/preferences", { data: { ...prefs, theme }, headers });
        const album = await findAlbum(page.request, 2);
        const artists = (await (await page.request.get("/api/v1/artists?limit=1")).json()) as { items: { id: string }[] };
        const tracks = (await (await page.request.get("/api/v1/tracks?limit=3&sort=title")).json()) as { items: { id: string }[] };
        const made = await page.request.post("/api/v1/playlists", { data: { name: unique("A11y playlist"), track_ids: tracks.items.map((t) => t.id) }, headers });
        const playlist = (await made.json()) as { id: string; name: string };
        try {
          await page.reload();
          const visit = async (path: string, name: string, ready: () => Promise<void>) => {
            await page.goto(path);
            await ready();
            await audit(page, name, findings);
          };
          const heading = (name: RegExp | string) => async () => void (await expect(page.getByRole("heading", { level: 1, name }).first()).toBeVisible());
          await visit("/", "home", heading(/(Good (morning|afternoon|evening)|Up late|Welcome), /));
          await visit("/library", "library", heading("Your Library"));
          if (album) await visit(`/albums/${album.id}`, "album", heading(album.title));
          if (artists.items[0]) await visit(`/artists/${artists.items[0].id}`, "artist", async () => void (await expect(page.getByRole("heading", { level: 1 }).first()).toBeVisible()));
          await visit(`/playlists/${playlist.id}`, "playlist", async () => void (await expect(page.getByTestId("playlist-entries").getByTestId("track-row").first()).toBeVisible()));
          await visit("/search?q=a", "search", async () => void (await expect(page.getByRole("combobox", { name: "Search your library" })).toBeVisible()));
          await visit("/stats?period=all", "stats", heading("Listening statistics"));
          await visit(`/wrapped/${new Date().getFullYear()}`, "wrapped", async () => void (await expect(page.getByRole("heading", { level: 1 }).first()).toBeVisible()));
          await visit("/notifications", "notifications", heading("Notifications"));
          for (const s of ["profile", "account", "playback", "notifications", "privacy", "devices", "overview", "users", "backups", "maintenance", "sso"]) {
            await visit(`/settings/${s}`, `settings/${s}`, async () => void (await expect(page.getByRole("heading", { level: 2 }).first()).toBeVisible()));
          }

          // Dialogs.
          await page.goto(`/playlists/${playlist.id}`);
          await page.getByTestId("playlist-share").click();
          await expect(page.getByTestId("share-dialog")).toBeVisible();
          await audit(page, "dialog: share", findings);
          await page.keyboard.press("Escape");
          await page.goto("/settings/notifications");
          await page.getByTestId("webhook-add").click();
          await expect(page.getByTestId("webhook-dialog")).toBeVisible();
          await audit(page, "dialog: add webhook", findings);
          await page.keyboard.press("Escape");
          await page.goto("/settings/account");
          await page.getByTestId("two-factor-enable").click();
          await expect(page.getByTestId("two-factor-setup")).toBeVisible();
          await audit(page, "dialog: 2FA setup", findings);
          await page.keyboard.press("Escape");

          // The player: playing, the queue and lyrics panels, the full-screen player.
          await page.goto(`/playlists/${playlist.id}`);
          await page.getByRole("button", { name: `Play ${playlist.name}` }).click();
          if (!mobile) {
            await expect(page.getByTestId("player-bar").getByTestId("now-playing")).toBeVisible();
            await audit(page, "player bar", findings);
            await page.getByTestId("player-queue-toggle").click();
            await audit(page, "queue panel", findings);
            await page.getByTestId("player-lyrics-toggle").click();
            await audit(page, "lyrics panel", findings);
            await page.getByRole("button", { name: "Full-screen player" }).click();
          } else {
            await page.getByTestId("mini-player").getByRole("button", { name: /^Open full-screen player/ }).click();
          }
          const full = page.getByRole("dialog", { name: "Now playing" });
          await expect(full).toBeVisible();
          await audit(page, "full-screen player", findings);
          await full.getByTestId("fullscreen-lyrics-toggle").click();
          await audit(page, "full-screen lyrics", findings);
          await full.getByRole("button", { name: "Queue" }).click();
          await audit(page, "full-screen queue", findings);
          const pause = full.getByTestId("player-play-pause");
          if (await pause.isVisible()) {
            if ((await pause.getAttribute("aria-label")) === "Pause") await pause.click();
          }
          await page.keyboard.press("Escape");
        } finally {
          await page.request.put("/api/v1/me/preferences", { data: prefs, headers });
          await page.request.delete(`/api/v1/playlists/${playlist.id}`, { headers });
        }
        await report(testInfo, findings);
      });
    });
  }
}
