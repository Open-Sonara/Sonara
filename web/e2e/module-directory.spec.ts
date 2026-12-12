import { expect, test, type Page } from "@playwright/test";
import { deleteUserAccount, login, unique } from "./helpers";

/**
 * Phase 22: the module directories. The stack has no directory configured, so the real page shows how to set one
 * up; a mocked answer shows both directories, an official and a community module, a skipped duplicate and the
 * install confirmation (cancelled: nothing is ever installed here).
 */

async function csrf(page: Page): Promise<string> {
  return (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "";
}

test.describe("module directories", () => {
  test("without a directory, the page explains how to configure one; people without system.manage can't reach it", async ({ page, browser, baseURL }) => {
    await login(page);
    const headers = { "X-CSRF-Token": await csrf(page) };
    await page.goto("/settings/modules");
    await page.getByRole("tab", { name: "Directory" }).click();
    await expect(page).toHaveURL(/tab=directory/);
    const empty = page.getByTestId("directory-not-configured");
    await expect(empty).toContainText("No module directory is configured, so modules are registered by their manifest address.");
    await expect(empty).toContainText("Directory addresses");
    await expect(empty).toContainText("SONARA_REGISTRY_URL");
    await expect(empty).toContainText("_PUBLIC_KEY");
    await expect(empty).toContainText("https://raw.githubusercontent.com/Open-Sonara/Sonara-Modules/main/registry.json");
    await expect(empty).toContainText("https://raw.githubusercontent.com/Open-Sonara/Sonara-Registry/main/registry.json");
    await expect(empty.getByRole("link", { name: /How module directories work/ })).toHaveAttribute("href", "https://github.com/Open-Sonara/Sonara-Docs/blob/main/MODULES.md#module-directories");
    await expect(page.locator("[data-testid=directory-status][data-kind=official]")).toContainText("Not set up");
    await expect(page.locator("[data-testid=directory-status][data-kind=community]")).toContainText("Not set up");
    // The addresses can be set here instead of in the server's environment (nothing is saved in this test).
    const community = page.getByTestId("directory-setting-community");
    await expect(community).toContainText("Server’s environment");
    await expect(community).toContainText("SONARA_COMMUNITY_MODULES_URL");
    await expect(community.getByTestId("directory-summary")).toHaveText("Off");
    await community.getByRole("button", { name: "Set here" }).click();
    await community.getByLabel("Address").fill("ftp://modules.example.org/registry.json");
    await community.getByRole("button", { name: "Save" }).click();
    await expect(community.getByRole("alert")).toContainText("must start with https://");
    await community.getByRole("button", { name: "Cancel" }).click();
    await expect(page.getByTestId("directory-setting-registry")).toContainText("SONARA_REGISTRY_URL");

    // Someone without system.manage.
    const username = unique("dirlistener");
    const password = "e2e directory passphrase";
    const created = await page.request.post("/api/v1/users", { data: { username, password, display_name: "E2E Listener", roles: ["user"] }, headers });
    expect(created.ok()).toBeTruthy();
    const user = (await created.json()) as { id: string };
    const other = await browser.newContext({ baseURL });
    try {
      const p = await other.newPage();
      await login(p, username, password);
      await p.goto("/settings/modules?tab=directory");
      await expect(p.getByText("You don’t have access to this page")).toBeVisible();
      expect((await p.request.get("/api/v1/modules/registry")).status()).toBe(403);
      expect((await p.request.get("/api/v1/modules/directories")).status()).toBe(403);
    } finally {
      await other.close();
      await deleteUserAccount(page.request, user.id, headers);
    }
  });

  test("both directories, official and community modules, a skipped duplicate and a cancelled community install", async ({ page }) => {
    await login(page);
    const installs: string[] = [];
    const release = (version: string, extra: Record<string, unknown> = {}) => ({
      version,
      manifest_url: `https://example.org/${version}/manifest.json`,
      manifest_sha256: "ab".repeat(32),
      manifest_signature: null,
      released_at: "2026-11-20T00:00:00Z",
      notes: `Release ${version}.`,
      changelog_url: "https://example.org/changelog",
      sonara_api_version: "1",
      minimum_sonara_version: "0.1.0",
      maximum_sonara_version: null,
      image: "ghcr.io/example/module",
      image_digest: "sha256:1234",
      problems: [],
      ...extra,
    });
    await page.route("**/api/v1/modules/registry", (route) =>
      route.fulfill({
        json: {
          configured: true,
          directories: [
            { kind: "official", configured: true, url: "https://example.org/official.json", name: "Sonara modules", verified: true, signature_required: true, fetched_at: "2026-11-28T09:00:00Z", error: null, module_count: 1, skipped: [] },
            {
              kind: "community",
              configured: true,
              url: "https://example.org/community.json",
              name: "Sonara community",
              verified: false,
              signature_required: false,
              fetched_at: "2026-11-27T09:00:00Z",
              error: "The address answered HTTP 503.",
              module_count: 1,
              skipped: [{ position: 3, id: "org.sonara.listening-journal", problems: ["also listed in the official directory"] }],
            },
          ],
          modules: [
            {
              id: "community.mock.lyrics",
              name: "Mock Lyrics Finder",
              description: "Finds lyrics from a community source.",
              author: "A Community Dev",
              license: "MIT",
              official: false,
              directory: "community",
              categories: ["metadata_provider"],
              repository: "https://github.com/example/lyrics",
              documentation: null,
              homepage: "http://insecure.example.org",
              security_review: { status: "unreviewed", reviewed_at: null, reviewer: null, notes: null, report_url: null },
              releases: [release("0.3.0", { image: "ghcr.io/example/lyrics", image_digest: null })],
              latest: "0.3.0",
              latest_compatible: "0.3.0",
              compatible: true,
              installed_version: null,
              installed_status: null,
              update_available: null,
            },
            {
              id: "org.sonara.listening-journal",
              name: "Listening Journal",
              description: "Keeps a journal of what you play.",
              author: "Sonara project",
              license: "AGPL-3.0",
              official: true,
              directory: "official",
              categories: ["ui_extension", "notification_integration"],
              repository: "https://github.com/Open-Sonara/Sonara-Modules",
              documentation: "https://github.com/Open-Sonara/Sonara-Modules#listening-journal",
              homepage: null,
              security_review: { status: "reviewed", reviewed_at: "2026-11-01T00:00:00Z", reviewer: "Sonara maintainers", notes: "No network access.", report_url: "https://example.org/review" },
              releases: [release("2.0.0-beta", { problems: ["It needs Sonara 9.0.0 or newer; this server runs 1.0.0."] }), release("1.1.0"), release("1.0.0")],
              latest: "2.0.0-beta",
              latest_compatible: "1.1.0",
              compatible: true,
              installed_version: null,
              installed_status: null,
              update_available: null,
            },
          ],
        },
      }),
    );
    await page.route("**/api/v1/modules/registry/*/install", (route) => {
      installs.push(route.request().url());
      return route.fulfill({ status: 500, json: { error: { code: "test", message: "No install in tests.", details: null, request_id: "x" } } });
    });

    await page.goto("/settings/modules?tab=directory");
    const official = page.locator("[data-testid=directory-status][data-kind=official]");
    await expect(official).toContainText("Sonara modules");
    await expect(official).toContainText("Signed");
    await expect(official).toContainText("1 module");
    const community = page.locator("[data-testid=directory-status][data-kind=community]");
    await expect(community).toContainText("Unverified: no signing key is configured");
    await expect(community).toContainText("The address answered HTTP 503. Showing the copy from");
    await community.getByText("1 entry couldn’t be read").click();
    await expect(community.getByTestId("directory-skipped")).toContainText("org.sonara.listening-journal: also listed in the official directory");

    // Official first, with badges, review and links (https only).
    const entries = page.getByTestId("directory-entry");
    await expect(entries.first()).toContainText("Listening Journal");
    const journal = entries.filter({ hasText: "Listening Journal" });
    await expect(journal).toContainText("Official");
    await expect(journal).toContainText("Security reviewed");
    await expect(journal).toContainText("Ui extension");
    await expect(journal).toContainText("Review by Sonara maintainers");
    await expect(journal.getByRole("link", { name: /Documentation/ })).toHaveAttribute("rel", "noopener noreferrer");
    const lyrics = entries.filter({ hasText: "Mock Lyrics Finder" });
    await expect(lyrics).toContainText("Community");
    await expect(lyrics).toContainText("Not reviewed");
    await expect(lyrics.getByRole("link", { name: /Homepage/ })).toHaveCount(0);

    // Details: releases newest first, with the image to copy.
    await journal.getByRole("button", { name: "Details" }).click();
    const releases = journal.getByTestId("directory-releases");
    const newest = releases.getByRole("listitem").first();
    await expect(newest).toContainText("2.0.0-beta");
    await expect(newest).toContainText("Can’t run here");
    await expect(newest).toContainText("It needs Sonara 9.0.0 or newer");
    await expect(newest.getByRole("button", { name: "Install 2.0.0-beta of Listening Journal" })).toBeDisabled();
    await expect(releases.getByRole("listitem").nth(1)).toContainText("1.1.0");
    await expect(releases).toContainText("ghcr.io/example/module@sha256:1234");
    await expect(releases).toContainText("Sonara 0.1.0 and newer · module API 1");

    // Filters.
    await page.getByLabel("Source").click();
    await page.getByRole("option", { name: "Community", exact: true }).click();
    await expect(entries).toHaveCount(1);
    await expect(entries.first()).toContainText("Mock Lyrics Finder");
    await page.getByLabel("Search modules").fill("nothing like this");
    await expect(page.getByText("No module matches.")).toBeVisible();
    await page.getByLabel("Search modules").fill("");

    // The install confirmation for a community module; cancelled.
    await lyrics.getByTestId("directory-install").click();
    const dialog = page.getByTestId("install-module");
    await expect(dialog).toContainText("registers the module switched off, with its permissions waiting for your review");
    await expect(dialog).toContainText("Sonara doesn’t run containers");
    await expect(dialog).toContainText("ghcr.io/example/lyrics");
    await expect(dialog.getByTestId("install-community-warning")).toContainText("It isn’t maintained by the Sonara project.");
    await expect(dialog.getByTestId("install-community-warning")).toContainText("Not reviewed");
    await dialog.getByRole("button", { name: "Cancel" }).click();
    await expect(dialog).toHaveCount(0);
    expect(installs).toEqual([]);
  });
});
