import { expect, test, type Page, type Route } from "@playwright/test";
import { findAlbum, login, unique } from "./helpers";

/**
 * Phase 25: themes, templates and the waveform seek bar. The stack has no registry configured, so the registry and
 * templates are answered here; uploaded themes are installed for real and removed again.
 */

const json = (route: Route, body: unknown, status = 200) => route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });

async function csrf(page: Page): Promise<string> {
  return (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "";
}

const DARK = {
  background: "#110e17",
  surface: "#1e1928",
  surface_alt: "#2a2436",
  text: "#f6f3fd",
  text_muted: "#a8a3b3",
  accent: "#a58df3",
  accent_text: "#110e17",
  border: "#2c2638",
  danger: "#ff6b81",
  success: "#4ade80",
  warning: "#fbbf24",
  focus: "#c4b5fd",
};
const LIGHT = {
  background: "#f6f1e7",
  surface: "#fffcf5",
  surface_alt: "#efe7d8",
  text: "#2b2420",
  text_muted: "#6b5f55",
  accent: "#b4492d",
  accent_text: "#ffffff",
  border: "#ddd2c0",
  danger: "#a8322b",
  success: "#2f6b3a",
  warning: "#8a5a0a",
  focus: "#b4492d",
};

function themeJson(id: string, name: string, dark: object = DARK) {
  return { id, name, version: "1.0.0", author: "E2E", license: "MIT", description: "A theme made by the end-to-end tests.", radius: 14, font: "serif", modes: { dark, light: LIGHT } };
}

test.describe("themes", () => {
  test.beforeEach(async ({ page }) => {
    await login(page);
  });

  test("an administrator uploads a theme (contrast checked), everyone can choose it, and it's removed again", async ({ page }) => {
    test.setTimeout(90_000);
    const headers = { "X-CSRF-Token": await csrf(page) };
    const id = `io.github.e2e.${unique("theme")}`;
    const name = `E2E Theme ${id.slice(-5)}`;
    const prefs = (await (await page.request.get("/api/v1/me/preferences")).json()) as { theme: string; theme_id?: string | null };
    const mode = prefs.theme === "light" ? "light" : "dark";
    try {
      await page.goto("/settings/themes");
      await expect(page.getByTestId("themes-admin")).toBeVisible();
      const upload = page.getByTestId("upload-theme");

      // Failing contrast: every failing pair is listed, and nothing can be installed.
      await upload.getByLabel("Theme JSON").fill(JSON.stringify(themeJson(id, name, { ...DARK, text_muted: "#333333", accent_text: "#a58df3" })));
      await upload.getByRole("button", { name: "Check the theme" }).click();
      const problems = upload.getByTestId("theme-problems");
      await expect(problems).toContainText("Dark colors:");
      await expect(problems).toContainText("text_muted on background is");
      await expect(problems).toContainText("accent_text on accent is");
      await expect(upload.getByRole("button", { name: "Install" })).toHaveCount(0);

      // Not JSON at all.
      await upload.getByLabel("Theme JSON").fill("{ nope");
      await upload.getByRole("button", { name: "Check the theme" }).click();
      await expect(upload.getByRole("alert")).toContainText("isn’t valid JSON");

      // A valid palette: the contrast report, then Install.
      await upload.getByLabel("Theme JSON").fill(JSON.stringify(themeJson(id, name), null, 2));
      await upload.getByRole("button", { name: "Check the theme" }).click();
      const report = upload.getByTestId("theme-check");
      await expect(report).toContainText(name);
      await expect(report.getByTestId("contrast-report")).toContainText("Muted text on Background");
      await expect(report.getByTestId("contrast-report")).toContainText("Readable");
      await upload.getByRole("button", { name: "Install" }).click();
      await expect(page.getByText(`${name} is installed.`)).toBeVisible();
      const row = page.getByTestId("installed-theme").filter({ hasText: name });
      await expect(row).toContainText("Uploaded");
      await expect(row).toContainText("Dark and light");
      await row.getByRole("button", { name: "Contrast report" }).click();
      await expect(row.getByTestId("contrast-report")).toContainText("Dark colors");

      // Everyone: choose it in Appearance; the colors, radius and font change at once.
      await page.goto("/settings/appearance");
      const choices = page.getByTestId("theme-choices");
      await expect(choices.getByTestId("theme-choice").first()).toHaveAttribute("data-theme-id", "sonara");
      await choices.locator(`[data-theme-id="${id}"]`).click();
      await expect(page.getByText(`${name} is in use.`)).toBeVisible();
      const expected = mode === "dark" ? DARK.background : LIGHT.background;
      await expect.poll(() => page.evaluate(() => document.documentElement.style.getPropertyValue("--background"))).toBe(expected);
      expect(await page.evaluate(() => document.documentElement.style.getPropertyValue("--radius"))).toBe("14px");
      expect(await page.evaluate(() => document.documentElement.style.fontFamily)).toContain("serif");
      expect(((await (await page.request.get("/api/v1/me/preferences")).json()) as { theme_id: string }).theme_id).toBe(id);
      // Cached for the next page load: it's there before the app has loaded anything.
      await page.reload();
      expect(await page.evaluate(() => document.documentElement.style.getPropertyValue("--background"))).toBe(expected);

      // Back to Sonara.
      await page.getByTestId("theme-choices").locator('[data-theme-id="sonara"]').click();
      await expect(page.getByText("Sonara is in use.")).toBeVisible();
      await expect.poll(() => page.evaluate(() => document.documentElement.style.getPropertyValue("--background"))).toBe("");

      // Switched off, then removed (confirmed).
      await page.goto("/settings/themes");
      const installed = page.getByTestId("installed-theme").filter({ hasText: name });
      await installed.getByRole("switch", { name: `Offer ${name}` }).click();
      await expect(installed).toContainText("Switched off");
      await installed.getByRole("button", { name: `Remove ${name}` }).click();
      await page.getByRole("alertdialog").getByRole("button", { name: "Remove theme" }).click();
      await expect(page.getByText(`${name} is removed.`)).toBeVisible();
      await expect(page.getByTestId("installed-theme").filter({ hasText: name })).toHaveCount(0);
    } finally {
      await page.request.delete(`/api/v1/themes/${encodeURIComponent(id)}`, { headers });
      if (prefs.theme_id) await page.request.put("/api/v1/me/preferences", { data: { ...prefs }, headers });
    }
  });

  test("without a registry, Themes and Templates explain how to configure one", async ({ page }) => {
    const catalog = (await (await page.request.get("/api/v1/registry")).json()) as { configured: boolean };
    test.skip(catalog.configured, "This server has a registry.");
    await page.goto("/settings/themes");
    const empty = page.getByTestId("registry-not-configured");
    await expect(empty).toContainText("SONARA_REGISTRY_URL");
    await expect(empty).toContainText("SONARA_REGISTRY_PUBLIC_KEY and SONARA_OFFICIAL_PUBLIC_KEY");
    await expect(empty).toContainText("https://raw.githubusercontent.com/Open-Sonara/Sonara-Registry/main/registry.json");
    await expect(empty).toContainText("On9oem6eztY1RJrXERwLe7Vvu5dPBvmMs+63A0OsP9g=");
    await page.goto("/manage");
    await page.getByTestId("templates-entry").click();
    await expect(page).toHaveURL(/\/templates$/);
    await expect(page.getByTestId("registry-not-configured")).toContainText("SONARA_REGISTRY_URL");
    // The module directories list the registry first.
    await page.goto("/settings/modules?tab=directory");
    await expect(page.locator("[data-testid=directory-status]").first()).toHaveAttribute("data-kind", "registry");
    await expect(page.locator("[data-testid=directory-status][data-kind=registry]")).toContainText("Not set up (SONARA_REGISTRY_URL)");
  });

  test("a custom accent is checked against the background: refused below 3:1, warned below 4.5:1 with a readable shade", async ({ page }) => {
    await page.goto("/settings/appearance");
    const prefs = (await (await page.request.get("/api/v1/me/preferences")).json()) as { theme: string; theme_id?: string | null; accent_color: string | null };
    test.skip(prefs.theme !== "dark" || Boolean(prefs.theme_id), "Checked against Sonara's dark background.");
    const input = page.getByRole("textbox", { name: "Custom colour", exact: true });
    await input.fill("#ab01e9");
    const warning = page.getByTestId("accent-warning");
    await expect(warning).toContainText("#ab01e9 is 3.63:1 against the dark background");
    await expect(warning).toContainText("accent-colored text will be hard to read");
    await expect(warning.getByRole("button", { name: "Use the readable shade #bc34ed" })).toBeVisible();
    await input.fill("#333333");
    await expect(page.getByTestId("accent-refused")).toContainText(/only \d+(\.\d+)?:1 against the dark background/);
    await page.getByRole("button", { name: "Apply", exact: true }).click();
    await expect(page.locator("#custom-accent-error")).toContainText("Accents need at least 3:1");
    // Nothing was saved.
    expect(((await (await page.request.get("/api/v1/me/preferences")).json()) as { accent_color: string | null }).accent_color).toBe(prefs.accent_color);
  });
});

test.describe("waveform seek bar", () => {
  test.beforeEach(async ({ page }) => {
    await login(page);
  });
  test.afterEach(async ({ page }) => {
    await page.unrouteAll({ behavior: "ignoreErrors" });
  });

  test("the player draws the track's loudness as an accessible slider, and falls back to the plain bar without a waveform", async ({ page }) => {
    const album = await findAlbum(page.request, 2);
    test.skip(!album, "Needs an album with two tracks.");
    // Phase 26: Sonara's own bar is the line; the waveform is a choice (made here, and put back afterwards).
    const headers = { "X-CSRF-Token": await csrf(page) };
    const before = (await (await page.request.get("/api/v1/me/preferences")).json()) as Record<string, unknown> & { theme_id?: string | null; preferences: Record<string, unknown> };
    await page.request.put("/api/v1/me/preferences", { data: { ...before, theme_id: before.theme_id ?? null, preferences: { ...before.preferences, waveform_seek: undefined, appearance: { overrides: { seek_bar: { style: "waveform" } } } } }, headers });
    try {
    // Only the album's first track "has been analyzed"; the others answer 404 (also when fetched earlier for a queue restored at load).
    const tracks = ((await (await page.request.get(`/api/v1/albums/${album!.id}`)).json()) as { tracks: { id: string }[] }).tracks;
    await page.route(/\/api\/v1\/tracks\/([^/]+)\/waveform$/, (route) =>
      route.request().url().includes(`/tracks/${tracks[0].id}/`)
        ? json(route, { bars: Array.from({ length: 160 }, (_, i) => Math.round(128 + 120 * Math.sin(i / 7))), count: 160, duration_ms: 200_000 })
        : json(route, { error: { code: "not_found", message: "Not analyzed yet." } }, 404),
    );
    await page.goto(`/albums/${album!.id}`);
    await page.getByTestId("collection-play").click();
    const bar = page.getByTestId("player-bar");
    const wave = bar.getByTestId("waveform-seek");
    await expect(wave).toBeVisible();
    expect(Number(await wave.getAttribute("data-bars"))).toBeGreaterThanOrEqual(24);
    const slider = wave.getByRole("slider", { name: "Seek" });
    await expect(slider).toHaveAttribute("aria-valuetext", /^\d+:\d\d of \d+:\d\d$/);
    // Keyboard seeking works like the plain bar: Home goes back to the start.
    await expect.poll(async () => Number(await slider.getAttribute("aria-valuenow")), { timeout: 15_000 }).toBeGreaterThanOrEqual(2);
    await slider.focus();
    await page.keyboard.press("Home");
    await expect.poll(async () => Number(await slider.getAttribute("aria-valuenow"))).toBeLessThan(2);

    // The next track has no waveform yet: the plain bar.
    await bar.getByRole("button", { name: "Next" }).click();
    await expect(bar.getByTestId("plain-seek")).toBeVisible();
    await expect(bar.getByTestId("waveform-seek")).toHaveCount(0);
    } finally {
      await page.request.put("/api/v1/me/preferences", { data: { ...before, theme_id: before.theme_id ?? null }, headers });
    }
  });

  test("Appearance has the Waveform progress bar switch, saved in your preferences", async ({ page }) => {
    const headers = { "X-CSRF-Token": await csrf(page) };
    const before = (await (await page.request.get("/api/v1/me/preferences")).json()) as Record<string, unknown> & { preferences: Record<string, unknown> };
    try {
      await page.goto("/settings/appearance");
      const toggle = page.getByRole("switch", { name: "Waveform progress bar" });
      // Phase 26: the switch is the seek bar override in preferences.appearance (on: the waveform; off: the line,
      // which is Sonara's own bar, so nothing is stored for it).
      const seekStyle = (p: { preferences: Record<string, unknown> }) => (p.preferences?.appearance as { overrides?: { seek_bar?: { style?: string } } } | undefined)?.overrides?.seek_bar?.style;
      const on = (await toggle.getAttribute("aria-checked")) === "true";
      await toggle.click();
      await expect(toggle).toHaveAttribute("aria-checked", String(!on));
      await expect.poll(async () => ["waveform", "mirrored", "dots", "module"].includes(seekStyle((await (await page.request.get("/api/v1/me/preferences")).json()) as { preferences: Record<string, unknown> }) ?? "")).toBe(!on);
    } finally {
      const { theme_id: _themeId, ...rest } = before;
      void _themeId;
      await page.request.put("/api/v1/me/preferences", { data: rest, headers });
    }
  });
});

test.describe("the Sonara registry (answered here)", () => {
  test.beforeEach(async ({ page }) => {
    await login(page);
  });
  test.afterEach(async ({ page }) => {
    await page.unrouteAll({ behavior: "ignoreErrors" });
  });

  const release = (version: string) => ({
    version,
    manifest_url: `https://example.org/${version}/manifest.json`,
    manifest_sha256: "a".repeat(64),
    manifest_signature: "sig",
    released_at: "2026-11-20T10:00:00Z",
    notes: null,
    changelog_url: null,
    sonara_api_version: "1",
    minimum_sonara_version: "1.0.0",
    maximum_sonara_version: null,
    image: null,
    image_digest: null,
    problems: [],
  });
  const entry = (over: Record<string, unknown>) => ({
    description: "",
    author: "Zoey Hart",
    license: "MIT",
    official: true,
    directory: "registry",
    categories: [],
    repository: "https://github.com/Open-Sonara/Sonara-Themes",
    documentation: null,
    homepage: null,
    security_review: { status: "reviewed", reviewed_at: "2026-11-20T10:00:00Z", reviewer: "Sonara maintainers", notes: null, report_url: null },
    releases: [release("1.0.0")],
    latest: "1.0.0",
    latest_compatible: "1.0.0",
    compatible: true,
    installed_version: null,
    installed_status: null,
    update_available: null,
    ...over,
  });
  const catalog = {
    configured: true,
    server_version: "1.0.0",
    themes: [entry({ id: "io.github.open-sonara.nocturne", name: "Nocturne", description: "Ink-black with a violet glow." }), entry({ id: "io.github.open-sonara.paper", name: "Paper", installed_version: "0.9.0", update_available: "1.0.0" })],
    templates: [
      entry({ id: "io.github.open-sonara.nocturne-layout", name: "Nocturne layout", kind: "layout", description: "The simple sidebar with Now Playing on the right." }),
      entry({ id: "io.github.community.late-night", name: "Late night", kind: "smart_playlist", official: false, security_review: { status: "unreviewed" } }),
    ],
  };

  test("browse and install a registry theme", async ({ page }) => {
    let installed: { id: string; body: unknown } | null = null;
    await page.route("**/api/v1/registry", (route) => json(route, catalog));
    await page.route(/\/api\/v1\/registry\/themes\/([^/]+)\/install$/, (route) => {
      const id = decodeURIComponent(route.request().url().split("/themes/")[1].split("/")[0]);
      installed = { id, body: route.request().postDataJSON() };
      return json(route, { action: "installed", theme: { id, name: "Nocturne", version: "1.0.0" } });
    });
    // Phase 26: the release is checked first (parts, contrast, required modules); this one needs no modules.
    await page.route(/\/api\/v1\/registry\/themes\/([^/]+)\/preview/, (route) =>
      json(route, {
        id: "io.github.open-sonara.nocturne",
        name: "Nocturne",
        version: "1.0.0",
        official: true,
        manifest_sha256: "a".repeat(64),
        components: null,
        contrast: { dark: { ok: true, checks: [{ foreground: "text", background: "background", ratio: 15.2, minimum: 4.5, ok: true }], warnings: [] } },
        requires: [],
        suggests: [],
      }),
    );
    await page.goto("/settings/themes");
    const list = page.getByTestId("registry-themes");
    const nocturne = list.locator('[data-theme-id="io.github.open-sonara.nocturne"]');
    await expect(nocturne).toContainText("Official");
    await expect(nocturne).toContainText("Security reviewed");
    await expect(list.locator('[data-theme-id="io.github.open-sonara.paper"]')).toContainText("Update available: 1.0.0");
    await nocturne.getByRole("button", { name: "Releases" }).click();
    await expect(nocturne.getByRole("list", { name: "Releases of Nocturne" })).toContainText("1.0.0");
    await nocturne.getByTestId("registry-theme-install").click();
    const dialog = page.getByTestId("registry-theme-dialog");
    await expect(dialog.getByTestId("contrast-report")).toContainText("Readable");
    await dialog.getByTestId("registry-theme-confirm").click();
    await expect(page.getByText("Nocturne is installed.")).toBeVisible();
    await expect(dialog).toHaveCount(0);
    expect(installed).toEqual({ id: "io.github.open-sonara.nocturne", body: {} });
  });

  test("preview and apply a layout template; templates you can't apply say why", async ({ page }) => {
    let applied: unknown = null;
    await page.route("**/api/v1/registry", (route) => json(route, catalog));
    await page.route("**/api/v1/registry/templates/io.github.open-sonara.nocturne-layout", (route) =>
      json(route, {
        id: "io.github.open-sonara.nocturne-layout",
        kind: "layout",
        name: "Nocturne layout",
        version: "1.0.0",
        author: "Zoey Hart",
        license: "MIT",
        description: "The simple sidebar (main pages, then your playlists), Now Playing open on the right.",
        content: { left: { style: "simple", mode: "standard", width: 240 }, right: { open: true, view: "now_playing", width: 280 }, player: "bar", density: "comfortable" },
        official: true,
        can_apply: true,
        manifest_sha256: "b".repeat(64),
      }),
    );
    await page.route("**/api/v1/registry/templates/io.github.open-sonara.nocturne-layout/apply", (route) => {
      applied = route.request().postDataJSON();
      return json(route, { kind: "layout", layout_id: "00000000-0000-4000-8000-0000000000aa", name: "My night" }, 201);
    });
    await page.route("**/api/v1/registry/templates/io.github.community.late-night", (route) =>
      json(route, { id: "io.github.community.late-night", kind: "smart_playlist", name: "Late night", version: "1.0.0", author: "", license: "", description: "", content: { rules: { match: "all", rules: [] }, sort: "random" }, official: false, can_apply: false, manifest_sha256: "c".repeat(64) }),
    );

    await page.goto("/settings/workspace");
    await page.getByTestId("layout-templates-link").click();
    await expect(page).toHaveURL(/\/templates\?kind=layout$/);
    const cards = page.getByTestId("template-card");
    await expect(cards).toHaveCount(1);
    const card = cards.first();
    await expect(card).toContainText("Nocturne layout");
    await expect(card).toContainText("Layout · by Zoey Hart · version 1.0.0");
    await expect(card).toContainText("Official");
    await card.getByRole("button", { name: "Preview Nocturne layout" }).click();
    const dialog = page.getByTestId("template-preview");
    await expect(dialog).toContainText("Simple style, standard, 240 px wide");
    await expect(dialog).toContainText("Open, showing Now Playing, 280 px wide");
    await dialog.getByLabel("Name").fill("My night");
    await dialog.getByRole("button", { name: "Apply" }).click();
    await expect(dialog.getByTestId("template-applied")).toContainText("Saved “My night” as a layout.");
    expect(applied).toEqual({ name: "My night" });
    await expect(dialog.getByRole("link", { name: /Open your layouts/ })).toHaveAttribute("href", "/settings/workspace");
    await dialog.getByRole("button", { name: "Done" }).click();

    // All kinds: a community smart playlist template this account can't apply (answered here).
    await page.getByLabel("Kind").click();
    await page.getByRole("option", { name: "All templates" }).click();
    const late = page.getByTestId("template-card").filter({ hasText: "Late night" });
    await expect(late).toContainText("Community");
    await expect(late).toContainText("Not reviewed");
    await late.getByRole("button", { name: "Preview Late night" }).click();
    await expect(page.getByTestId("template-cannot-apply")).toContainText("can’t apply smart playlist templates");
    await expect(page.getByTestId("template-preview").getByRole("button", { name: "Apply" })).toHaveCount(0);
  });
});
