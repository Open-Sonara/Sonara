import { expect, test, type APIRequestContext, type Locator, type Page } from "@playwright/test";
import { findAlbum, login, removeModule, titleFromRowLabel, unique } from "./helpers";

/** Tracks that decode, from albums with two or more (the one-track fixture album holds a stub that "ends" at 0:00). */
async function decodableTracks(request: APIRequestContext, count: number): Promise<{ id: string }[]> {
  const { items } = (await (await request.get("/api/v1/albums?sort=title&limit=100")).json()) as { items: { id: string; track_count: number }[] };
  const tracks: { id: string }[] = [];
  for (const album of items.filter((a) => a.track_count >= 2)) {
    tracks.push(...((await (await request.get(`/api/v1/albums/${album.id}`)).json()) as { tracks: { id: string }[] }).tracks);
    if (tracks.length >= count) break;
  }
  return tracks.slice(0, count);
}

/** A playlist holding `tracks` (removed again by the returned function). */
async function makePlaylist(page: Page, tracks: { id: string }[]): Promise<{ id: string; remove: () => Promise<void> }> {
  const headers = { "X-CSRF-Token": (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "" };
  const made = await page.request.post("/api/v1/playlists", { data: { name: unique("E2E tap to play") }, headers });
  expect(made.ok()).toBeTruthy();
  const { id } = (await made.json()) as { id: string };
  expect((await page.request.post(`/api/v1/playlists/${id}/tracks`, { data: { track_ids: tracks.map((t) => t.id) }, headers })).ok()).toBeTruthy();
  return { id, remove: async () => void (await page.request.delete(`/api/v1/playlists/${id}`, { headers })) };
}

const seconds = (text: string) => text.split(":").reduce((total, part) => total * 60 + Number(part), 0);
const escapeRegExp = (text: string) => text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");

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

test.describe("playing on a phone (390px)", () => {
  test("a tap on a playlist row plays that track with the rest after it; the mini-player skips back and forward; the full-screen player seeks and keeps its controls under the queue", async ({ page }) => {
    await login(page);
    const tracks = await decodableTracks(page.request, 4);
    test.skip(tracks.length < 3, "Needs three tracks. Set E2E_LIBRARY_PATH when running the setup project.");
    const playlist = await makePlaylist(page, tracks);
    const width = page.viewportSize()!.width;
    const onScreen = async (locator: Locator) => {
      await expect(locator).toBeVisible();
      const box = (await locator.boundingBox())!;
      expect(box.x).toBeGreaterThanOrEqual(0);
      expect(box.x + box.width).toBeLessThanOrEqual(width);
    };
    // The third track gets a title too long for a phone: the full-screen player has to truncate it.
    const long = "A title long enough that a phone has to cut it short, and then some more words after that";
    await page.route(`**/api/v1/playlists/${playlist.id}/entries**`, async (route) => {
      const response = await route.fetch();
      const body = (await response.json()) as { items: { track: { title: string } | null }[] };
      if (body.items[2]?.track) body.items[2].track.title = long;
      await route.fulfill({ response, json: body });
    });
    // The player reads a track's details again when it starts.
    await page.route(`**/api/v1/tracks/${tracks[2].id}`, async (route) => {
      const response = await route.fetch();
      await route.fulfill({ response, json: { ...((await response.json()) as object), title: long } });
    });
    try {
      await page.goto(`/playlists/${playlist.id}`);
      const rows = page.getByTestId("track-row");
      await expect(rows).toHaveCount(tracks.length);
      const titles = (await rows.evaluateAll((els) => els.map((el) => el.getAttribute("aria-label")))).map(titleFromRowLabel);

      // One tap on the second row plays that track (phones have no double-click, and no hover to show its Play button).
      await rows.nth(1).getByText(titles[1], { exact: true }).tap();
      await expect(rows.nth(1)).toHaveAttribute("aria-current", "true");
      const mini = page.getByTestId("mini-player");
      await expect(mini.getByTitle(titles[1], { exact: true })).toBeVisible();
      const controls = mini.getByRole("group", { name: "Playback" });
      await expect(controls.getByRole("button", { name: "Pause" })).toBeVisible();

      // Previous right away goes back a track (a few seconds in, it starts this one over); Next comes back.
      const previous = controls.getByRole("button", { name: "Previous" });
      const first = mini.getByTitle(titles[0], { exact: true });
      await previous.tap();
      // A few seconds in (a slow machine), Previous starts the song over first; the next tap then goes back a track.
      try {
        await expect(first).toBeVisible({ timeout: 2000 });
      } catch {
        await previous.tap();
        await expect(first).toBeVisible();
      }
      await controls.getByRole("button", { name: "Next" }).tap();
      await expect(mini.getByTitle(titles[1], { exact: true })).toBeVisible();
      await controls.getByRole("button", { name: "Pause" }).tap();
      await expect(controls.getByRole("button", { name: "Play" })).toBeVisible();

      // The queue is the playlist, from the tapped track on.
      await mini.getByRole("button", { name: /^Open full-screen player/ }).tap();
      const player = page.getByRole("dialog", { name: "Now playing" });
      await expect(player).toBeVisible();
      const queueToggle = player.getByRole("button", { name: "Queue", exact: true });
      await queueToggle.tap();
      await expect(player.getByRole("region", { name: "Now playing" })).toContainText(titles[1]);
      const upNext = player.getByRole("region", { name: "Up next" }).getByRole("listitem");
      for (const [i, title] of titles.slice(2).entries()) await expect(upNext.nth(i)).toContainText(title);
      // Long titles truncate: the rows' buttons stay on screen and nothing scrolls sideways.
      expect(await player.locator("[data-np-panel]").evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(0);
      await onScreen(upNext.first().getByRole("button", { name: /^Remove .* from the queue$/ }));

      // Under the queue (which takes the controls' place): the seek bar, previous, play/pause and next.
      const strip = player.getByTestId("fullscreen-mini-controls");
      await expect(strip.getByRole("slider", { name: "Seek" })).toBeVisible();
      await strip.getByRole("button", { name: "Play" }).tap();
      await expect(strip.getByRole("button", { name: "Pause" })).toBeVisible();
      // A queued track plays with one tap.
      await upNext.first().getByRole("button", { name: new RegExp(`^Play ${escapeRegExp(titles[2])}`) }).tap();
      await expect(player.getByRole("region", { name: "Now playing" })).toContainText(titles[2]);

      // Back to the controls, which fit the screen with the long title (it used to push the heart and Next off it).
      await queueToggle.tap();
      await expect(strip).toBeHidden();
      await expect(player.getByText(long, { exact: true })).toBeVisible();
      await onScreen(player.getByTestId("like-button"));
      await onScreen(player.getByRole("button", { name: "Next" }));
      // A tap three quarters along the seek bar moves there.
      const bar = player.locator("[data-seek-style]");
      await onScreen(bar);
      const box = (await bar.boundingBox())!;
      expect(box.height).toBeGreaterThanOrEqual(24);
      await page.touchscreen.tap(box.x + box.width * 0.75, box.y + box.height / 2);
      await expect.poll(async () => seconds(await player.getByTestId("seek-elapsed").innerText())).toBeGreaterThan(10);
      const playPause = player.getByTestId("player-play-pause");
      if ((await playPause.getAttribute("aria-label")) === "Pause") await playPause.tap();
      await expect(playPause).toHaveAttribute("aria-label", "Play");
    } finally {
      await playlist.remove();
    }
  });

  test("a touch and hold on a row opens its menu instead of playing it", async ({ page }) => {
    await login(page);
    const album = await findAlbum(page.request, 2);
    test.skip(!album, "Needs an album. Set E2E_LIBRARY_PATH when running the setup project.");
    await page.goto(`/albums/${album!.id}`);
    await expect(page.getByTestId("track-row").first()).toBeVisible();
    // A row that isn't the remembered queue's current track.
    const row = page.locator('[data-testid="track-row"]:not([aria-current])').first();
    const title = titleFromRowLabel(await row.getAttribute("aria-label"));
    await row.scrollIntoViewIfNeeded();
    const box = (await row.boundingBox())!;
    // Touch down on the row, hold, lift (Playwright has no touch and hold of its own).
    const cdp = await page.context().newCDPSession(page);
    const point = { x: box.x + box.width / 2, y: box.y + box.height / 2 };
    await cdp.send("Input.dispatchTouchEvent", { type: "touchStart", touchPoints: [point] });
    await page.waitForTimeout(800);
    await cdp.send("Input.dispatchTouchEvent", { type: "touchEnd", touchPoints: [] });
    const sheet = page.getByRole("dialog", { name: title });
    await expect(sheet).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(sheet).toBeHidden();
    await expect(page.getByTestId("track-row").filter({ has: page.getByText(title, { exact: true }) }).first()).not.toHaveAttribute("aria-current", "true");
  });
});

test.describe("a tablet (820px, touch)", () => {
  test.use({ viewport: { width: 820, height: 1180 } });

  test("plays a row on one tap and shows each row's heart, with the wide layout", async ({ page }) => {
    await login(page);
    const album = await findAlbum(page.request, 2);
    test.skip(!album, "Needs an album. Set E2E_LIBRARY_PATH when running the setup project.");
    await page.goto(`/albums/${album!.id}`);
    await expect(page.getByTestId("player-bar")).toBeVisible();
    const row = page.getByTestId("track-row").nth(1);
    // No hover on a touch screen: the heart can't wait for one.
    await expect(row.getByTestId("like-button")).toHaveCSS("opacity", "1");
    const title = titleFromRowLabel(await row.getAttribute("aria-label"));
    // On the title: the album and artist names beside it are links here.
    await row.getByText(title, { exact: true }).tap();
    await expect(row).toHaveAttribute("aria-current", "true");
    const bar = page.getByTestId("player-bar");
    await expect(bar.getByTitle(title, { exact: true })).toBeVisible();
    const playPause = bar.getByTestId("player-play-pause");
    if ((await playPause.getAttribute("aria-label")) === "Pause") await playPause.tap();
    await expect(playPause).toHaveAttribute("aria-label", "Play");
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
    // The equalizer (its view depends on what another spec left saved: graphic bands or parametric ones).
    await expect(page.getByRole("region", { name: "Equalizer" })).toBeVisible();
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
    // On a phone the lyrics take the controls' place; the bar under them still has the seek bar and play/pause.
    const strip = player.getByTestId("fullscreen-mini-controls");
    await onScreen(strip.getByRole("slider", { name: "Seek" }));
    const stripPlayPause = strip.getByTestId("player-play-pause");
    if ((await stripPlayPause.getAttribute("aria-label")) === "Pause") await stripPlayPause.click();
    await expect(stripPlayPause).toHaveAttribute("aria-label", "Play");
    // Closing the lyrics brings the controls back.
    await player.getByTestId("fullscreen-lyrics-toggle").click();
    await expect(strip).toBeHidden();
    const playPause = player.getByTestId("player-play-pause");
    await expect(playPause).toBeVisible();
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
        // Phase 40: Settings → Backups moved to the Vault center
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
        ["/settings/integrations/scrobbling", "scrobble-services"],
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
        // Phase 40: Sonara Vault's recovery pages.
        ["/vault/explorer", "vault-explorer"],
        ["/vault/restores", "vault-restores"],
        ["/vault/recycle-bin", "vault-recycle-bin"],
        ["/vault/revisions", "vault-revisions"],
        ["/vault/restore-tests", "vault-restore-tests"],
        ["/vault/recovery-mode", "vault-recovery-mode"],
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
      await page.goto("/insights?period=lifetime");
      await expect(page.getByTestId("insights-steps").or(page.getByText("Nothing played yet"))).toBeVisible();
      await noOverflow();
    } finally {
      await page.request.delete(`/api/v1/playlists/${id}`, { headers: { "X-CSRF-Token": token } });
    }
  });
});
