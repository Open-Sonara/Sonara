import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page, type TestInfo } from "@playwright/test";
import { closeSidePanel, findAlbum, login, removeModule, unique } from "./helpers";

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
        test.setTimeout(480_000); // about 3 minutes on a developer's machine, up to twice as long on CI's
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
        // The default accent: the account may use a custom one, which isn’t what these checks are about. Restored below.
        await page.request.put("/api/v1/me/preferences", { data: { ...prefs, theme, accent_color: null }, headers });
        const album = await findAlbum(page.request, 2);
        const artists = (await (await page.request.get("/api/v1/artists?limit=1")).json()) as { items: { id: string }[] };
        const tracks = (await (await page.request.get("/api/v1/tracks?limit=3&sort=title")).json()) as { items: { id: string }[] };
        const made = await page.request.post("/api/v1/playlists", { data: { name: unique("A11y playlist"), track_ids: tracks.items.map((t) => t.id) }, headers });
        const playlist = (await made.json()) as { id: string; name: string };
        let compositionId: string | null = null;
        let moduleId: string | null = null;
        let compilationId: string | null = null;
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
          await visit("/insights?period=lifetime", "insights", async () => void (await expect(page.getByTestId("insights-over-time").or(page.getByText("Nothing played yet"))).toBeVisible()));
          await visit("/insights/settings", "insights settings", async () => void (await expect(page.getByTestId("insights-preferences")).toBeVisible()));
          await visit(`/wrapped/${new Date().getFullYear()}`, "wrapped", async () => void (await expect(page.getByRole("heading", { level: 1 }).first()).toBeVisible()));
          await visit("/notifications", "notifications", heading("Notifications"));
          await visit("/library/recognition", "recognition", async () => void (await expect(page.getByTestId("recognition-summary")).toBeVisible()));
          // A job with suggestions, answered here because a test stack usually can't fingerprint, so the review markup is audited too.
          const sample = ((await (await page.request.get("/api/v1/tracks?limit=1&sort=title")).json()) as { items: Record<string, unknown>[] }).items[0];
          if (sample) {
            const jobs = /\/api\/v1\/recognition\?/;
            const now = new Date().toISOString();
            const candidate = (key: string, score: number, extra: object) => ({ key, provider: "local", providers: ["local"], score, method: "fingerprint", recording_id: null, track_id: null, title: "Night Drive", artist: "Example Artist", album: "Example Album", duration_s: 201, ...extra });
            await page.route(jobs, (route) =>
              route.fulfill({
                json: {
                  total: 1,
                  items: [
                    {
                      id: "00000000-0000-4000-8000-000000000001",
                      status: "review",
                      reason: "generic_title",
                      best_score: 0.82,
                      candidates: [candidate("a", 0.82, { track_id: sample.id }), candidate("b", 0.61, { provider: "acoustid", providers: ["acoustid"], method: "checksum" })],
                      providers: ["local", "acoustid"],
                      error: null,
                      attempts: 1,
                      next_attempt_at: null,
                      decided_at: null,
                      created_at: now,
                      updated_at: now,
                      track: sample,
                    },
                  ],
                },
              }),
            );
            await visit("/library/recognition", "recognition: job", async () => void (await expect(page.getByTestId("recognition-candidate").first()).toBeVisible()));
            await page.unroute(jobs);
          }
          await visit("/library/duplicates", "duplicates", async () => void (await expect(page.getByTestId("duplicate-tiers")).toBeVisible()));
          await visit("/library/duplicates?tier=4", "duplicates: related", async () => void (await expect(page.getByTestId("duplicate-tier-help")).toContainText("dismissed")));
          for (const s of ["profile", "account", "playback", "notifications", "privacy", "devices", "overview", "users", "maintenance", "sso", "recognition", "duplicates", "inbox", "developer", "developer/docs", "videos", "integrations", "workspace", "versions", "modules", "compilations", "discovery", "visualizer"]) {
            await visit(`/settings/${s}`, `settings/${s}`, async () => void (await expect(page.getByRole("heading", { level: 2 }).first()).toBeVisible()));
          }
          // Phase 40: the Vault center's operations pages (Settings → Backups redirects to its overview).
          for (const [path, testId] of [
            ["/settings/backups", "backup-now"],
            ["/vault/points", "vault-shell"],
            ["/vault/policies", "policy-new"],
            ["/vault/policies/new", "policy-name"],
            ["/vault/destinations", "destination-add"],
            ["/vault/schedule", "vault-shell"],
            ["/vault/jobs", "vault-shell"],
            ["/vault/health", "vault-health"],
            ["/vault/operations", "vault-shell"],
            ["/vault/usage", "vault-usage"],
            ["/vault/reports", "report-create"],
            ["/vault/settings", "vault-server-settings"],
          ] as const) {
            await visit(path, `vault ${path}`, async () => void (await expect(page.getByTestId(testId)).toBeVisible()));
          }
          // API keys for other services, once they've loaded (the loop above may audit the page before).
          await visit("/settings/integrations#api-keys", "settings/integrations: API keys", async () => void (await expect(page.getByTestId("service-keys-audd")).toBeVisible()));
          // Phase 43: scrobbling, with the administrators' switches.
          await visit("/settings/integrations/scrobbling", "settings/integrations/scrobbling", async () => {
            await expect(page.getByTestId("scrobble-services")).toBeVisible();
            await expect(page.getByTestId("scrobbling-server")).toBeVisible();
          });

          // Phases 14–16: imports with the link box, the videos review page.
          await visit("/imports", "imports: link", async () => void (await expect(page.getByTestId("link-import")).toBeVisible()));
          // Phase 17: the workspace pages.
          await visit("/your-library", "your library", async () => void (await expect(page.getByRole("heading", { level: 1, name: "Your Library" })).toBeVisible()));
          await visit("/manage", "management center", async () => void (await expect(page.getByTestId("management-center")).toBeVisible()));
          await visit("/administration", "administration", async () => void (await expect(page.getByTestId("administration-center")).toBeVisible()));
          await visit("/library/videos", "videos: review", async () => void (await expect(page.getByRole("heading", { level: 1, name: "Videos to review" })).toBeVisible()));
          // Phase 18: versions (a song made for the check is deleted afterwards).
          await visit("/versions", "versions: browse", heading("Versions"));
          await visit("/versions/live", "versions: one type", async () => void (await expect(page.getByTestId("version-type-tracks")).toBeVisible()));
          await visit("/library/version-review", "versions: review", heading("Version review"));
          if (tracks.items[0]) await visit(`/tracks/${tracks.items[0].id}`, "track: versions", async () => void (await expect(page.getByTestId("track-versions")).toBeVisible()));
          compositionId = ((await (await page.request.post("/api/v1/compositions", { data: { title: unique("A11y song") }, headers })).json()) as { id: string }).id;
          await visit(`/compositions/${compositionId}`, "composition", async () => void (await expect(page.getByTestId("composition-page")).toBeVisible()));
          // Phase 19: a registered (not enabled) module's page, the add dialog and event webhooks.
          const a11yModule = `community.e2e.${unique("a11y")}`;
          const registered = await page.request.post("/api/v1/modules", {
            data: { manifest: { id: a11yModule, name: "A11y module", version: "1.0.0", description: "Checked by the accessibility run.", author: "E2E", license: "MIT", sonara_api_version: "1", runtime: "container", capabilities: ["ui_extension"], permissions: ["library:read"], entrypoint: "http://example-module:8080", config_schema: { folder: { type: "string", title: "Folder", required: true }, token: { type: "string", title: "Token", secret: true }, mode: { type: "string", title: "Mode", enum: ["fast", "full"] } } } },
            headers,
          });
          if (registered.ok()) moduleId = a11yModule;
          if (moduleId) {
            await visit(`/settings/modules/${moduleId}`, "module page", async () => void (await expect(page.getByTestId("module-page")).toBeVisible()));
            await page.getByRole("tab", { name: /Permissions/ }).click();
            await audit(page, "module page: permissions", findings);
            await page.getByRole("tab", { name: "Settings" }).click();
            await expect(page.getByTestId("module-config")).toBeVisible();
            await audit(page, "module page: settings", findings);
          }
          await visit("/settings/modules", "modules", async () => void (await expect(page.getByTestId("modules-list").or(page.getByText("No modules yet"))).toBeVisible()));
          await page.getByTestId("add-module-button").click();
          await expect(page.getByTestId("add-module")).toBeVisible();
          await audit(page, "dialog: add a module", findings);
          await page.keyboard.press("Escape");
          await visit("/settings/developer#event-webhooks", "event webhooks", async () => void (await expect(page.getByTestId("event-webhooks")).toBeVisible()));
          await page.getByTestId("event-webhook-add").click();
          await expect(page.getByTestId("event-choices")).toBeVisible();
          await audit(page, "dialog: event webhook", findings);
          await page.keyboard.press("Escape");
          // Phase 20: compilation imports, an editor with chapters (timeline markers are sliders) and the process dialog.
          const longest = ((await (await page.request.get("/api/v1/tracks?limit=200&sort=title")).json()) as { items: { id: string; duration_ms: number; segment: unknown }[] }).items
            .filter((t) => !t.segment)
            .sort((a, b) => b.duration_ms - a.duration_ms)[0];
          if (longest) {
            const made = await page.request.post("/api/v1/compilations", { data: { track_id: longest.id, name: "A11y compilation" }, headers: headers });
            if (made.ok()) {
              compilationId = ((await made.json()) as { id: string }).id;
              await page.request.post(`/api/v1/compilations/${compilationId}/parse`, { data: { text: "0:00 One\n0:08 Two\n0:14 Three", format: "auto" }, headers: headers });
            }
          }
          await visit("/compilations", "compilations", async () => void (await expect(page.getByTestId("compilations-page")).toBeVisible()));
          if (compilationId) {
            await visit(`/compilations/${compilationId}`, "compilation editor", async () => void (await expect(page.getByTestId("timeline-marker").first()).toBeVisible()));
            await page.getByTestId("timeline-marker").first().focus();
            await audit(page, "compilation editor: marker focused", findings);
            await page.getByTestId("process-button").click();
            await expect(page.getByTestId("process-dialog")).toBeVisible();
            await audit(page, "dialog: process compilation", findings);
            await page.keyboard.press("Escape");
          }
          // Phase 22: the module directories, not configured on the stack, and a mocked pair of directories.
          await visit("/settings/modules?tab=directory", "modules: directory (not configured)", async () => void (await expect(page.getByTestId("directory-not-configured")).toBeVisible()));
          const registryRoute = "**/api/v1/modules/registry";
          await page.route(registryRoute, (route) => route.fulfill({ json: {
            configured: true,
            directories: [
              { kind: "official", configured: true, url: "https://example.org/official.json", name: "Sonara modules", verified: true, signature_required: true, fetched_at: "2026-11-28T09:00:00Z", error: null, module_count: 1, skipped: [] },
              { kind: "community", configured: true, url: "https://example.org/community.json", name: "Community", verified: false, signature_required: false, fetched_at: "2026-11-27T09:00:00Z", error: "The address answered HTTP 503.", module_count: 1, skipped: [{ position: 2, id: "org.dup", problems: ["also listed in the official directory"] }] },
            ],
            modules: [
              { id: "org.sonara.journal", name: "Listening Journal", description: "Keeps a journal.", author: "Sonara project", license: "AGPL-3.0", official: true, directory: "official", categories: ["ui_extension"], repository: "https://github.com/Open-Sonara/Sonara-Modules", documentation: null, homepage: null, security_review: { status: "reviewed", reviewed_at: "2026-11-01T00:00:00Z", reviewer: "Maintainers", notes: null, report_url: null }, releases: [{ version: "1.0.0", manifest_url: "https://example.org/m.json", manifest_sha256: "ab", manifest_signature: null, released_at: "2026-11-20T00:00:00Z", notes: "First.", changelog_url: null, sonara_api_version: "1", minimum_sonara_version: "0.1.0", maximum_sonara_version: null, image: "ghcr.io/x/journal", image_digest: "sha256:12", problems: [] }], latest: "1.0.0", latest_compatible: "1.0.0", compatible: true, installed_version: null, installed_status: null, update_available: null },
              { id: "community.mock.flagged", name: "Flagged Thing", description: "Not great.", author: "Someone", license: "MIT", official: false, directory: "community", categories: ["theme"], repository: null, documentation: null, homepage: null, security_review: { status: "flagged", reviewed_at: null, reviewer: null, notes: "Phones home.", report_url: null }, releases: [{ version: "0.1.0", manifest_url: "https://example.org/f.json", manifest_sha256: "cd", manifest_signature: null, released_at: null, notes: null, changelog_url: null, sonara_api_version: "2", minimum_sonara_version: null, maximum_sonara_version: null, image: null, image_digest: null, problems: ["It needs Sonara API version 2; this server has 1."] }], latest: "0.1.0", latest_compatible: null, compatible: false, installed_version: null, installed_status: null, update_available: null },
            ],
          } }));
          await visit("/settings/modules?tab=directory", "modules: directories", async () => void (await expect(page.getByTestId("directory-entry").first()).toBeVisible()));
          await page.getByTestId("directory-entry").first().getByRole("button", { name: "Details" }).click();
          await audit(page, "modules: directory details", findings);
          await page.getByTestId("directory-install").first().click();
          await expect(page.getByTestId("install-module")).toBeVisible();
          await audit(page, "dialog: install a module", findings);
          await page.keyboard.press("Escape");
          await page.unroute(registryRoute);
          // Phase 21: Discover with service suggestions (mocked: the stack has no internet), and the wishlist.
          const externalRoute = "**/api/v1/discover/external";
          await page.route(externalRoute, (route) => route.fulfill({ json: {
            generated_at: new Date().toISOString(),
            enabled: true,
            sources: [{ id: "deezer", name: "Deezer" }],
            sections: [
              {
                id: "because",
                section: "because",
                seed: "Nova Lines",
                title: "Because you play Nova Lines",
                subtitle: "From artists like the ones you play.",
                items: [1, 2, 3].map((n) => ({
                  id: `a11y-${n}`,
                  section: "because",
                  seed: "Nova Lines",
                  score: 0.9,
                  confidence: null,
                  reasons: [{ code: "similar_artist", text: "Similar to Nova Lines, whom you play often." }],
                  providers: ["deezer"],
                  status: "new",
                  related_track_id: null,
                  local_track: null,
                  wishlisted: n === 2,
                  recording: { id: `a11y-rec-${n}`, title: `A fairly long suggested title ${n}`, artists: ["Mock Band"], album: "Mock Album", duration_ms: 200000, release_year: 2026, explicit: false, artwork_url: null, preview_url: "https://cdns-preview-1.dzcdn.net/stream/a11y.mp3", genres: [], links: [{ provider: "deezer", name: "Deezer", url: "https://www.deezer.com/track/1" }], local_track_id: null },
                })),
              },
            ],
          } }));
          await visit("/discover", "discover: services", async () => void (await expect(page.getByTestId("candidate-card").first()).toBeVisible()));
          await page.unroute(externalRoute);
          await visit("/wishlist", "wishlist", async () => void (await expect(page.getByTestId("wishlist-page")).toBeVisible()));
          // Phase 12: the inbox and its quarantine.
          await visit("/library/inbox", "inbox", async () => void (await expect(page.getByTestId("inbox-status")).toBeVisible()));
          await visit("/library/inbox?tab=quarantine", "inbox: quarantine", async () => void (await expect(page.getByTestId("quarantine")).toBeVisible()));

          // Phase 13: Rewind, its story (the stack's real history), the quiz and challenges.
          await visit("/rewind", "rewind", async () => void (await expect(page.getByTestId("rewind-achievements")).toBeVisible()));
          const rewindYears = ((await (await page.request.get("/api/v1/rewind/periods")).json()) as { years: { year: number }[] }).years;
          if (rewindYears[0]) {
            await visit(`/rewind/${rewindYears[0].year}`, "rewind: story", async () => void (await expect(page.getByTestId("rewind-story").or(page.getByText("Not enough listening yet"))).toBeVisible()));
            if (await page.getByTestId("rewind-show-all").isVisible()) {
              await page.getByTestId("rewind-show-all").click();
              await expect(page.getByTestId("rewind-story-all")).toBeVisible();
              await audit(page, "rewind: all cards", findings);
            }
          }
          await visit("/rewind/quiz", "rewind: quiz start", async () => void (await expect(page.getByTestId("quiz-start")).toBeVisible()));
          await visit("/rewind/challenge", "rewind: challenges", async () => void (await expect(page.getByTestId("challenge-create")).toBeVisible()));
          const quizRoute = /\/api\/v1\/rewind\/quizzes\/a11y-quiz$/;
          const questionRoute = /\/api\/v1\/rewind\/quizzes\/a11y-quiz\/questions\/0$/;
          await page.route(quizRoute, (route) =>
            route.fulfill({
              json: {
                id: "a11y-quiz",
                period: null,
                difficulty: "normal",
                challenge_id: null,
                time_bonus: true,
                practice: false,
                question_count: 1,
                next_question: 0,
                answers: [],
                score: 0,
                correct: 0,
                streak: 0,
                finished_at: null,
              },
            }),
          );
          await page.route(questionRoute, (route) =>
            route.fulfill({ json: { index: 0, type: "most_played", prompt: "Which of these did you play most?", media: {}, choices: [{ label: "Song A" }, { label: "Song B" }, { label: "Song C" }, { label: "Song D" }] } }),
          );
          await visit("/rewind/quiz/a11y-quiz", "rewind: quiz question", async () => void (await expect(page.getByTestId("quiz-question")).toBeVisible()));
          await page.unroute(quizRoute);
          await page.unroute(questionRoute);

          // Phase 40: Sonara Vault's recovery pages.
          for (const [path, name, testId] of [
            ["/vault/explorer", "vault: explorer", "vault-explorer"],
            ["/vault/restores", "vault: restores", "vault-restores"],
            ["/vault/recycle-bin", "vault: recycle bin", "vault-recycle-bin"],
            ["/vault/revisions", "vault: revisions", "vault-revisions"],
            ["/vault/restore-tests", "vault: restore tests", "vault-restore-tests"],
            ["/vault/recovery-mode", "vault: recovery mode", "vault-recovery-mode"],
          ] as const) {
            await visit(path, name, async () => void (await expect(page.getByTestId(testId)).toBeVisible()));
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
          // Phase 44: the Visualizer in the player: the view in place of the artwork, its Adjust menu, immersive and ambient.
          const vizToggle = full.getByTestId("fullscreen-visualizer-toggle");
          if (await vizToggle.isVisible()) {
            await vizToggle.click();
            await expect(full.getByTestId("viz-preset-menu")).not.toContainText("Starting…", { timeout: 20_000 });
            await audit(page, "visualizer: view", findings);
            await full.getByTestId("viz-adjust-toggle").click();
            await expect(page.getByTestId("viz-adjust")).toBeVisible();
            await audit(page, "visualizer: adjust", findings);
            await page.keyboard.press("Escape");
            // About this picture, with the song's Timeline section; then "Save a picture or clip".
            await full.getByTestId("viz-info-toggle").click();
            await expect(page.getByTestId("viz-timeline")).toBeVisible();
            await audit(page, "visualizer: about this picture", findings);
            await page.keyboard.press("Escape");
            await full.getByTestId("viz-capture-open").click();
            await expect(page.getByRole("dialog", { name: "Save a picture or clip" })).toBeVisible();
            await audit(page, "visualizer: save a picture or clip", findings);
            await page.keyboard.press("Escape");
            await expect(page.getByRole("dialog", { name: "Save a picture or clip" })).toBeHidden();
            await full.getByTestId("viz-open-immersive").click();
            await expect(page.getByTestId("viz-immersive")).toBeVisible();
            await audit(page, "visualizer: immersive", findings);
            await page.keyboard.press("Escape");
            await full.getByTestId("viz-open-ambient").click();
            await expect(page.getByTestId("viz-ambient-clock")).toBeVisible();
            await audit(page, "visualizer: ambient", findings);
            await page.keyboard.press("Escape");
            await expect(full.getByTestId("viz-view")).toBeVisible();
            await vizToggle.click();
          }
          const pause = full.getByTestId("player-play-pause");
          if (await pause.isVisible()) {
            if ((await pause.getAttribute("aria-label")) === "Pause") await pause.click();
          }
          await page.keyboard.press("Escape");
        } finally {
          await page.request.put("/api/v1/me/preferences", { data: prefs, headers });
          await closeSidePanel(page);
          await page.request.delete(`/api/v1/playlists/${playlist.id}`, { headers });
          if (compositionId) await page.request.delete(`/api/v1/compositions/${compositionId}`, { headers });
          if (moduleId) await removeModule(page.request, moduleId, headers);
          if (compilationId) await page.request.delete(`/api/v1/compilations/${compilationId}?remove_virtual_tracks=true`, { headers });
        }
        await report(testInfo, findings);
      });

      // Phase 44: the Visualizer's center, in a test of its own (with the rest, one test took longer than CI's machines allow).
      test("the Visualizer's pages and dialogs have no serious or critical axe findings", async ({ page }, testInfo) => {
        test.setTimeout(240_000);
        const findings: Finding[] = [];
        const mobile = width === 360;
        await login(page);
        const headers = { "X-CSRF-Token": await csrf(page) };
        const prefs = await (await page.request.get("/api/v1/me/preferences")).json();
        await page.request.put("/api/v1/me/preferences", { data: { ...prefs, theme, accent_color: null }, headers });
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
          await visit("/visualizer?preset=builtin%3Aaurora", "visualizer", async () => {
            await expect(page.getByTestId("viz-opened").getByTestId("viz-preset")).toBeVisible();
            await expect(page.getByTestId("viz-presets").getByTestId("viz-preset").first()).toBeVisible();
          });
          await visit("/visualizer?category=spectrum", "visualizer preset dialog", async () => {
            await page.getByTestId("viz-presets").getByTestId("viz-preset-menu").first().click();
            await page.getByTestId("viz-menu-details").click();
            await expect(page.getByTestId("viz-preset-dialog")).toBeVisible();
          });
          await visit("/visualizer/collections", "visualizer collections", async () => void (await expect(page.getByRole("heading", { level: 2, name: "Collections" })).toBeVisible()));
          const vizCollection = (await (await page.request.post("/api/v1/visualizer/collections", { data: { name: unique("A11y collection"), config: { items: [{ ref: "builtin:aurora", weight: 1 }, { ref: "builtin:minimal", weight: 2 }], order: "weighted" } }, headers })).json()) as { id: string };
          try {
            await visit(`/visualizer/collections/${vizCollection.id}`, "visualizer collection", async () => void (await expect(page.getByTestId("viz-collection-items")).toBeVisible()));
          } finally {
            await page.request.delete(`/api/v1/visualizer/collections/${vizCollection.id}`, { headers });
          }
          await visit("/visualizer/rules", "visualizer rules", async () => void (await expect(page.getByTestId("viz-rules").or(page.getByText("No rules yet"))).toBeVisible()));
          await visit("/visualizer/settings", "visualizer settings", async () => void (await expect(page.getByTestId("viz-flashing")).toBeVisible()));
          // Phase 44 (U4): timelines, the list and the editor with a marker selected and the list of everything open
          if (tracks.items[0]) {
            const doc = { format: "sonara.visualizer.timeline", version: 1, meta: { name: unique("A11y timeline") }, markers: [{ id: "chorus", time: 2, kind: "chorus", label: "", basis: "person" }], tracks: [{ id: "preset", target: "preset", enabled: true, keys: [{ time: 0, value: "builtin:aurora", ease: "hold" }] }] };
            const timeline = (await (await page.request.post("/api/v1/visualizer/timelines", { data: { track_id: tracks.items[0].id, document: doc, enabled: false }, headers })).json()) as { timeline: { id: string } };
            try {
              await visit("/visualizer/timelines", "visualizer timelines", async () => void (await expect(page.getByTestId("viz-timelines")).toBeVisible()));
              await visit(`/visualizer/timelines/${timeline.timeline.id}`, "visualizer timeline editor", async () => {
                if (mobile) {
                  // Narrower than the strip needs: the list is the editor.
                  await page.getByTestId("viz-entry-row").first().click();
                  await expect(page.getByTestId("viz-entry-form")).toBeVisible();
                  return;
                }
                await page.getByTestId("viz-timeline-marker").first().click();
                await expect(page.getByTestId("viz-entry-form")).toBeVisible();
                await page.getByTestId("viz-timeline-list-toggle").click();
                await expect(page.getByTestId("viz-entry-list")).toBeVisible();
              });
            } finally {
              await page.request.delete(`/api/v1/visualizer/timelines/${timeline.timeline.id}`, { headers });
            }
          }
          // Phase 44 (U5): displays and overlays, an overlay's builder, lights, adding a light, a display, a playlist's own picture
          await visit("/visualizer/displays", "visualizer displays", async () => void (await expect(page.getByRole("heading", { level: 2, name: "Who may follow your music" })).toBeVisible()));
          const vizOverlay = await page.request.post("/api/v1/visualizer/overlays", { data: { name: unique("A11y overlay") }, headers });
          if (vizOverlay.ok()) {
            const { id } = (await vizOverlay.json()) as { id: string };
            try {
              await visit(`/visualizer/displays/overlays/${id}`, "visualizer overlay builder", async () => void (await expect(page.getByTestId("overlay-preview")).toBeVisible()));
            } finally {
              await page.request.delete(`/api/v1/visualizer/overlays/${id}`, { headers });
            }
          }
          await visit("/visualizer/lights", "visualizer lights", async () => void (await expect(page.getByRole("heading", { level: 2, name: "Your lights" })).toBeVisible()));
          await visit("/visualizer/lights/devices/new", "visualizer new light", async () => {
            await page.getByRole("radio", { name: /Home Assistant/ }).check();
            await page.getByRole("textbox", { name: "Address" }).fill("http://192.168.7.11:8123");
            await expect(page.getByText(/token travels unencrypted/)).toBeVisible();
          });
          await visit("/visualizer-display", "visualizer display", async () => void (await expect(page.getByTestId("display-status")).toBeVisible()));
          await visit(`/playlists/${playlist.id}`, "visualizer for a playlist", async () => {
            await expect(page.getByTestId("playlist-entries").getByTestId("track-row").first()).toBeVisible();
            const more = page.getByRole("button", { name: /^More actions for / }).first();
            await more.click();
            const item = page.getByRole("menuitem", { name: "Visualizer for this playlist…" });
            if (await item.isVisible().catch(() => false)) {
              await item.click();
              await expect(page.getByTestId("viz-for-dialog")).toBeVisible();
            } else await page.keyboard.press("Escape");
          });
          // The preset editor (U3): every part, on a phone the summaries that say they need a wider screen, and the layer picker.
          await visit("/visualizer/edit/builtin%3Aaurora", "visualizer editor", async () => void (await expect(page.getByTestId("viz-edit-simple")).toBeVisible()));
          for (const [tab, id] of [["Layers", "viz-edit-layers"], ["React to music", "viz-edit-react"], ["Nodes", "viz-edit-nodes"], ["Controls", "viz-edit-controls"], ["Details", "viz-edit-details"]] as const) {
            await page.getByRole("tab", { name: tab }).click();
            await expect(page.getByTestId(id).or(page.getByTestId("viz-edit-wider"))).toBeVisible();
            await audit(page, `visualizer editor: ${tab}`, findings);
          }
          if (!mobile) {
            await page.getByRole("tab", { name: "Layers" }).click();
            await page.getByTestId("viz-add-layer").click();
            await expect(page.getByTestId("viz-layer-picker")).toBeVisible();
            await audit(page, "visualizer editor: layer picker", findings, '[data-testid="viz-layer-picker"]');
            await page.keyboard.press("Escape");
          }
        } finally {
          await page.request.put("/api/v1/me/preferences", { data: prefs, headers });
          await closeSidePanel(page);
          await page.request.delete(`/api/v1/playlists/${playlist.id}`, { headers });
        }
        await report(testInfo, findings);
      });
    });
  }
}
