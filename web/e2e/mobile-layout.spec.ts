import { expect, test, type Locator } from "@playwright/test";
import { findAlbum, login, removeModule, unique } from "./helpers";

test.describe("mobile layout (390px)", () => {
  test("shows the bottom tab bar and mini-player instead of the sidebar", async ({ page }) => {
    await login(page);

    const tabBar = page.getByTestId("mobile-tab-bar");
    await expect(tabBar).toBeVisible();
    for (const label of ["Home", "Search", "Discover", "Library"]) {
      await expect(tabBar.getByRole("link", { name: new RegExp(`^${label}`) })).toBeVisible();
    }
    // The mini-player shows the remembered queue's track, or the empty state.
    const mini = page.getByTestId("mini-player");
    await expect(mini).toBeVisible();
    await expect(mini.getByRole("button", { name: /^(Play|Pause)$/ })).toBeVisible();
    await expect(page.getByTestId("player-bar")).toBeHidden();
    await expect(page.getByRole("complementary", { name: "Your Library" })).toBeHidden();

    // No horizontal scrolling at 390px.
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    expect(overflow).toBeLessThanOrEqual(0);

    await tabBar.getByRole("link", { name: /^Search/ }).click();
    await expect(page.getByRole("combobox", { name: "Search your library" })).toBeVisible();

    await tabBar.getByRole("link", { name: /^Library/ }).click();
    await expect(page.getByRole("heading", { level: 1, name: "Your Library" })).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)).toBeLessThanOrEqual(0);

    // Profile and settings live in the profile menu (top bar), not in the tabs.
    await page.getByTestId("user-menu-trigger").click();
    await page.getByRole("menuitem", { name: "Profile" }).click();
    await expect(page).toHaveURL(/\/settings\/profile$/);
    const settingsOverflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    expect(settingsOverflow).toBeLessThanOrEqual(0);
  });

  test("track menus are bottom sheets on a phone: Add to playlist opens as a dialog and Rate opens in place, on screen", async ({ page }) => {
    await login(page);
    const album = await findAlbum(page.request, 1);
    test.skip(!album, "Needs an album. Set E2E_LIBRARY_PATH when running the setup project.");
    await page.goto(`/albums/${album!.id}`);
    const row = page.getByTestId("track-row").first();
    const title = ((await row.getAttribute("aria-label")) ?? "").split(" by ")[0];
    const width = page.viewportSize()!.width;
    const onScreen = async (locator: Locator) => {
      const box = await locator.boundingBox();
      expect(box).not.toBeNull();
      expect(box!.x).toBeGreaterThanOrEqual(0);
      expect(box!.x + box!.width).toBeLessThanOrEqual(width);
    };

    await row.getByRole("button", { name: `More actions for ${title}` }).click();
    const sheet = page.getByRole("dialog", { name: title });
    await expect(sheet).toBeVisible();
    await onScreen(sheet);
    await sheet.getByRole("button", { name: "Add to playlist…" }).click();
    const dialog = page.getByTestId("add-to-playlist-dialog");
    await expect(dialog).toBeVisible();
    await onScreen(dialog);
    await page.keyboard.press("Escape");
    await expect(dialog).toBeHidden();

    await row.getByRole("button", { name: `More actions for ${title}` }).click();
    await sheet.getByRole("button", { name: /^(Rate|Rated)/ }).click();
    const star = sheet.getByRole("button", { name: "5 stars" });
    await expect(star).toBeVisible();
    await onScreen(star);
    await page.keyboard.press("Escape");
  });
});

test.describe("player surfaces at 360px", () => {
  test.use({ viewport: { width: 360, height: 780 } });

  test("playback and device settings, the device menu, lyrics and the sound menu fit a small phone", async ({ page }) => {
    await login(page);
    const width = 360;
    const noOverflow = async () => expect(await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)).toBeLessThanOrEqual(0);
    const onScreen = async (locator: Locator) => {
      await expect(locator).toBeVisible();
      const box = (await locator.boundingBox())!;
      expect(box.x).toBeGreaterThanOrEqual(0);
      expect(box.x + box.width).toBeLessThanOrEqual(width);
    };

    await page.goto("/settings/playback");
    await expect(page.getByTestId("eq-bands")).toBeVisible();
    await noOverflow();
    await page.goto("/settings/devices");
    await expect(page.getByTestId("device-row").filter({ hasText: "This device" })).toBeVisible({ timeout: 15_000 });
    await noOverflow();

    // An album whose tracks decode: the one-track fixture album holds a stub file that "ends" at 0:00.
    const album = await findAlbum(page.request, 2);
    test.skip(!album, "Needs an album. Set E2E_LIBRARY_PATH when running the setup project.");
    await page.goto(`/albums/${album!.id}`);
    await page.getByTestId("collection-play").click();
    const mini = page.getByTestId("mini-player");
    await expect(mini.getByRole("button", { name: /^Open full-screen player/ })).toBeVisible();
    await mini.getByTestId("device-picker").click();
    await onScreen(page.getByTestId("device-popover"));
    await page.keyboard.press("Escape");
    await noOverflow();

    await mini.getByRole("button", { name: /^Open full-screen player/ }).click();
    const player = page.getByRole("dialog", { name: "Now playing" });
    await expect(player).toBeVisible();
    await player.getByTestId("fullscreen-lyrics-toggle").click();
    await expect(player.getByTestId("lyrics-panel")).toBeVisible();
    expect(await player.evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(0);
    await player.getByTestId("sound-menu").click();
    await onScreen(page.getByTestId("sound-popover"));
    await page.keyboard.press("Escape");
    // On a phone the lyrics replace the controls; close them to pause.
    await player.getByTestId("fullscreen-lyrics-toggle").click();
    const playPause = player.getByTestId("player-play-pause");
    await expect(playPause).toBeVisible();
    if ((await playPause.getAttribute("aria-label")) === "Pause") await playPause.click();
    await expect(playPause).toHaveAttribute("aria-label", "Play");
  });
});

test.describe("sharing, notifications, privacy and statistics at 360px", () => {
  test.use({ viewport: { width: 360, height: 780 } });

  test("the bell panel, the share dialog, the activity tab and notification settings fit a small phone", async ({ page }) => {
    await login(page);
    const width = 360;
    const noOverflow = async () => expect(await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)).toBeLessThanOrEqual(0);
    const onScreen = async (locator: Locator) => {
      await expect(locator).toBeVisible();
      const box = (await locator.boundingBox())!;
      expect(box.x).toBeGreaterThanOrEqual(0);
      expect(box.x + box.width).toBeLessThanOrEqual(width);
    };
    const token = (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "";
    const made = await page.request.post("/api/v1/playlists", { data: { name: "E2E narrow sharing" }, headers: { "X-CSRF-Token": token } });
    expect(made.ok()).toBeTruthy();
    const { id } = (await made.json()) as { id: string };
    try {
      await page.getByTestId("notification-bell").click();
      await onScreen(page.getByTestId("notification-panel"));
      await page.keyboard.press("Escape");

      await page.goto(`/playlists/${id}`);
      await page.getByRole("tab", { name: "Activity" }).click();
      await expect(page.getByTestId("playlist-activity")).toContainText("You created the playlist");
      await noOverflow();
      await page.getByTestId("playlist-share").click();
      const dialog = page.getByTestId("share-dialog");
      await onScreen(dialog);
      expect(await dialog.evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(0);
      await page.keyboard.press("Escape");

      await page.goto("/settings/notifications");
      await expect(page.getByTestId("notification-categories")).toBeVisible();
      await noOverflow();
      await page.goto("/settings/privacy");
      await expect(page.getByTestId("download-my-data")).toBeVisible();
      await noOverflow();
      for (const [path, testId] of [
        ["/settings/account", "two-factor-status"],
        ["/settings/overview", "overview-tracks"],
        ["/settings/sso", "oidc-redirect-uri"],
        ["/settings/backups", "backup-now"],
        ["/settings/maintenance", "update-status"],
        ["/settings/recognition", "recognition-settings"],
        ["/settings/duplicates", "duplicate-settings"],
        ["/library/recognition", "recognition-summary"],
        ["/library/duplicates", "duplicate-tiers"],
        ["/library/inbox", "inbox-status"],
        ["/library/inbox?tab=quarantine", "quarantine"],
        ["/settings/inbox", "inbox-settings"],
        ["/rewind", "rewind-periods"],
        ["/rewind/all", "rewind-period"],
        ["/rewind/quiz", "quiz-start"],
        ["/rewind/challenge", "challenge-create"],
        ["/settings/developer", "api-keys"],
        ["/settings/developer/docs", "developer-docs"],
        ["/settings/videos", "video-preferences"],
        ["/settings/integrations", "music-services"],
        ["/settings/integrations#api-keys", "service-keys-acrcloud"],
        ["/settings/privacy", "public-profile"],
        ["/imports", "link-import"],
        ["/your-library", "library-sidebar"],
        ["/manage", "management-center"],
        ["/administration", "administration-center"],
        ["/settings/workspace", "workspace-settings"],
        ["/versions", "versions-browse"],
        ["/versions/live", "version-type-tracks"],
        ["/library/version-review", "version-review"],
        ["/settings/versions", "versions-settings"],
        ["/settings/playback", "version-preferences"],
        ["/settings/modules", "modules-page"],
        ["/settings/developer#event-webhooks", "event-webhooks"],
        ["/compilations", "compilations-page"],
        ["/settings/compilations", "compilation-settings"],
        ["/wishlist", "wishlist-page"],
        ["/settings/modules?tab=directory", "directory-not-configured"],
        ["/settings/discovery", "discovery-preferences"],
      ] as const) {
        await page.goto(path);
        await expect(page.getByTestId(testId)).toBeVisible();
        await noOverflow();
      }
      // Phase 19: a registered module's page (removed again below).
      const mobileModule = `community.e2e.${unique("mobile")}`;
      const made = await page.request.post("/api/v1/modules", {
        data: { manifest: { id: mobileModule, name: "Mobile module with a fairly long name", version: "1.0.0", sonara_api_version: "1", runtime: "container", capabilities: ["ui_extension"], permissions: ["library:read", "events:subscribe"], events: ["track.discovered"], entrypoint: "http://example-module:8080" } },
        headers: { "X-CSRF-Token": token },
      });
      if (made.ok()) {
        try {
          await page.goto(`/settings/modules/${mobileModule}`);
          await expect(page.getByTestId("module-page")).toBeVisible();
          await noOverflow();
          await page.getByRole("tab", { name: /Permissions/ }).click();
          await expect(page.getByTestId("module-permissions")).toBeVisible();
          await noOverflow();
        } finally {
          await removeModule(page.request, mobileModule, { "X-CSRF-Token": token });
        }
      }
      // Phase 22: the module directories (mocked).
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
      await page.goto("/settings/modules?tab=directory");
      await expect(page.getByTestId("directory-entry").first()).toBeVisible();
      await page.getByTestId("directory-entry").first().getByRole("button", { name: "Details" }).click();
      await noOverflow();
      expect(await page.evaluate(() => window.innerWidth)).toBeLessThanOrEqual(page.viewportSize()!.width);
      await page.getByTestId("directory-install").first().click();
      await onScreen(page.getByTestId("install-module"));
      await page.keyboard.press("Escape");
      await page.unroute(registryRoute);
      // Phase 21: Discover with service suggestions (mocked: the stack has no internet).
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
      await page.goto("/discover");
      await expect(page.getByTestId("candidate-card").first()).toBeVisible();
      await noOverflow();
      expect(await page.evaluate(() => window.innerWidth)).toBeLessThanOrEqual(page.viewportSize()!.width);
      await page.unroute(externalRoute);
      // Phase 20: the compilation editor (removed again below).
      let compilationId: string | null = null;
      try {
        const longest = ((await (await page.request.get("/api/v1/tracks?limit=200&sort=title")).json()) as { items: { id: string; duration_ms: number; segment: unknown }[] }).items
            .filter((t) => !t.segment)
            .sort((a, b) => b.duration_ms - a.duration_ms)[0];
          if (longest) {
            const made = await page.request.post("/api/v1/compilations", { data: { track_id: longest.id, name: "A11y compilation" }, headers: { "X-CSRF-Token": token } });
            if (made.ok()) {
              compilationId = ((await made.json()) as { id: string }).id;
              await page.request.post(`/api/v1/compilations/${compilationId}/parse`, { data: { text: "0:00 One\n0:08 Two\n0:14 Three", format: "auto" }, headers: { "X-CSRF-Token": token } });
            }
          }
        if (compilationId) {
          await page.goto(`/compilations/${compilationId}`);
          await expect(page.getByTestId("chapter-table")).toBeVisible();
          await noOverflow();
          // A wide table scrolls in its own box; the phone keeps its width (no zoomed-out layout).
          expect(await page.evaluate(() => window.innerWidth)).toBeLessThanOrEqual(page.viewportSize()!.width);
          await page.getByTestId("process-button").click();
          await onScreen(page.getByTestId("process-dialog"));
          await page.keyboard.press("Escape");
        }
      } finally {
        if (compilationId) await page.request.delete(`/api/v1/compilations/${compilationId}?remove_virtual_tracks=true`, { headers: { "X-CSRF-Token": token } });
      }
      // Phase 18: a track's versions page.
      const firstTrack = ((await (await page.request.get("/api/v1/tracks?limit=1&sort=title")).json()) as { items: { id: string }[] }).items[0];
      if (firstTrack) {
        await page.goto(`/tracks/${firstTrack.id}`);
        await expect(page.getByTestId("track-versions")).toBeVisible();
        await noOverflow();
      }
      await page.goto(`/playlists/${id}`);
      await expect(page.getByRole("combobox", { name: "Filter by genre" })).toBeVisible();
      await noOverflow();
      await page.goto("/stats?period=all");
      await expect(page.getByRole("heading", { name: "Listening statistics" })).toBeVisible();
      await expect(page.getByTestId("stats-overview").or(page.getByText("No listening in this period"))).toBeVisible();
      await noOverflow();
    } finally {
      await page.request.delete(`/api/v1/playlists/${id}`, { headers: { "X-CSRF-Token": token } });
    }
  });
});
