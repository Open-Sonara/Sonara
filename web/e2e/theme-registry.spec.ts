import { expect, test, type Route } from "@playwright/test";
import { login } from "./helpers";

/**
 * Phase 26: themes that need modules, and an interface-only (static) module from the registry. The stack has no
 * registry configured, so the registry, the release previews and the installs are answered here; nothing is
 * installed on the server.
 */

const json = (route: Route, body: unknown, status = 200) => route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });

const SPECTRUM = "io.github.open-sonara.spectrum";
const NOCTURNE = "io.github.open-sonara.nocturne";
const DARK = {
  background: "#0c0a12",
  surface: "#16131f",
  surface_alt: "#201b2c",
  text: "#f3f0fa",
  text_muted: "#a49db3",
  accent: "#b18cff",
  accent_text: "#0c0a12",
  border: "#2a2438",
  danger: "#ff6b81",
  success: "#4ade80",
  warning: "#fbbf24",
  focus: "#c9b3ff",
};
const CONTRAST = { dark: { ok: true, checks: [{ foreground: "text", background: "background", ratio: 17.1, minimum: 4.5, ok: true }], warnings: [] } };

const release = (version: string) => ({
  version,
  manifest_url: `https://example.org/${version}/manifest.json`,
  manifest_sha256: "a".repeat(64),
  manifest_signature: "sig",
  released_at: "2026-11-27T10:00:00Z",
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
  releases: [release("1.1.0")],
  latest: "1.1.0",
  latest_compatible: "1.1.0",
  compatible: true,
  installed_version: null,
  installed_status: null,
  update_available: null,
  ...over,
});

test.describe("themes that need modules (answered here)", () => {
  test.beforeEach(async ({ page }) => {
    await login(page);
  });
  test.afterEach(async ({ page }) => {
    await page.unrouteAll({ behavior: "ignoreErrors" });
  });

  test("a registry theme's preview, installed with the module it needs, then links to review it", async ({ page }) => {
    const installs: unknown[] = [];
    await page.route("**/api/v1/registry", (route) =>
      json(route, { configured: true, server_version: "1.0.0", themes: [entry({ id: NOCTURNE, name: "Nocturne", description: "Ink-black with a violet glow." })], templates: [] }),
    );
    await page.route(/\/api\/v1\/registry\/themes\/[^/]+\/preview/, (route) =>
      json(route, {
        id: NOCTURNE,
        name: "Nocturne",
        version: "1.1.0",
        official: true,
        manifest_sha256: "b".repeat(64),
        components: {
          seek_bar: { style: "module", bars: 100, gap: 1, rounded: true, component: `${SPECTRUM}:bars`, fallback: "mirrored" },
          player_bar: { layout: "standard", artwork: "rounded", background: "solid" },
          now_playing: { artwork: "vinyl", chips: true, background: "none", artwork_component: null, visualizer: `${SPECTRUM}:spectrum` },
          sidebar: { style: "solid", active: "tint", icons: true },
          cards: { artwork_radius: null, artists: "circle", shadow: "none", hover: "lift", titles: "below" },
          buttons: { shape: "pill", style: "solid" },
          track_rows: { striped: false, artwork: true, numbers: true, hover: "tint" },
          headers: { style: "plain" },
          background: { style: "solid", gradient_angle: 180, component: null },
          typography: { heading_font: null, scale: 1, heading_weight: 700, letter_spacing: "normal", uppercase_labels: false },
          effects: { glow: "none", blur: false, motion: "full", borders: "subtle", scrollbars: "default" },
          icons: { stroke: "regular" },
        },
        contrast: CONTRAST,
        requires: [{ id: SPECTRUM, minimum_version: "1.0.0", status: "missing", installed_version: null, in_registry: true, name: "Spectrum", registry_version: "1.0.0", official: true }],
        suggests: [],
      }),
    );
    await page.route(/\/api\/v1\/registry\/themes\/[^/]+\/install$/, (route) => {
      installs.push(route.request().postDataJSON());
      return json(route, {
        action: "installed",
        theme: { id: NOCTURNE, name: "Nocturne", version: "1.1.0" },
        modules: [{ id: SPECTRUM, action: "installed", status: "registered", version: "1.0.0", needs_review: ["ui:custom_code"] }],
      });
    });

    await page.goto("/settings/themes");
    await page.locator(`[data-testid=registry-theme][data-theme-id="${NOCTURNE}"]`).getByTestId("registry-theme-install").click();
    const dialog = page.getByTestId("registry-theme-dialog");
    await expect(dialog.getByRole("heading", { name: "Install Nocturne 1.1.0?" })).toBeVisible();
    const parts = dialog.getByTestId("theme-parts");
    await expect(parts).toContainText(`Seek bar: module, component ${SPECTRUM}:bars, fallback mirrored`);
    await expect(parts).toContainText(`Now Playing: artwork vinyl, visualizer ${SPECTRUM}:spectrum`);
    await expect(parts).toContainText("Buttons: pill");
    await expect(parts).not.toContainText("Sidebar");
    await expect(dialog.getByTestId("contrast-report")).toContainText("Readable");
    const requirement = dialog.getByTestId("theme-preview-requirement");
    await expect(requirement).toContainText("Spectrum");
    await expect(requirement).toContainText("Not installed");
    await expect(requirement).toContainText("Official");
    await expect(requirement).toContainText("the registry offers 1.0.0");
    await expect(dialog).toContainText("the parts that use it show Sonara’s built-in look");

    await dialog.getByRole("checkbox", { name: /Also install the required modules/ }).check();
    await expect(dialog).not.toContainText("the parts that use it show Sonara’s built-in look");
    await dialog.getByTestId("registry-theme-confirm").click();
    await expect(page.getByText("Nocturne is installed. Everyone can choose it")).toBeVisible();
    expect(installs).toEqual([{ with_requirements: true }]);

    // Afterwards: what happened to the module, and where to review its permissions.
    await expect(dialog.getByRole("heading", { name: "Nocturne is installed" })).toBeVisible();
    const result = dialog.getByTestId("registry-theme-module");
    await expect(result).toHaveAttribute("data-action", "installed");
    await expect(result).toContainText("Spectrum");
    await expect(result).toContainText("Installed 1.0.0, switched off");
    await expect(result.getByRole("link", { name: "Review its permission (ui:custom_code), then enable it" })).toHaveAttribute("href", `/settings/modules/${SPECTRUM}`);
    await dialog.getByRole("button", { name: "Done" }).click();
    await expect(dialog).toHaveCount(0);
  });

  test("an installed theme lists the modules it uses, with their status, and warns when they aren't enabled", async ({ page }) => {
    const real = (await (await page.request.get("/api/v1/themes")).json()) as { items: unknown[]; selected: string | null; defaults: unknown };
    const theme = {
      id: NOCTURNE,
      name: "Nocturne",
      version: "1.1.0",
      author: "Zoey Hart",
      license: "MIT",
      description: "Ink-black with a violet glow.",
      official: true,
      source: "registry",
      enabled: true,
      modes: { dark: DARK },
      radius: 12,
      font: "system",
      components: real.defaults,
      preview_url: null,
      background_url: null,
      backgrounds: {},
      requires: [
        { id: SPECTRUM, minimum_version: "1.0.0", status: "installed", name: "Spectrum", version: "1.0.0" },
        { id: "io.github.someone.vinyl", minimum_version: null, status: "missing", name: null, version: null },
      ],
      suggests: [],
      contrast: CONTRAST,
      installed_at: "2026-11-28T10:00:00Z",
      updated_at: "2026-11-28T10:00:00Z",
    };
    await page.route("**/api/v1/themes", (route) => (route.request().method() === "GET" ? json(route, { items: [theme], selected: real.selected, defaults: real.defaults }) : route.fallback()));
    await page.goto("/settings/themes");
    const row = page.locator(`[data-testid=installed-theme][data-theme-id="${NOCTURNE}"]`);
    await expect(row).toContainText("Needs modules");
    const requirements = row.getByTestId("theme-requirement");
    await expect(requirements).toHaveCount(2);
    await expect(requirements.nth(0)).toContainText("Installed, not enabled");
    await expect(requirements.nth(0)).toContainText("needs 1.0.0 or newer");
    await expect(requirements.nth(0).getByRole("link", { name: "Spectrum" })).toHaveAttribute("href", `/settings/modules/${SPECTRUM}`);
    await expect(requirements.nth(1)).toContainText("Not installed");
    await expect(requirements.nth(1).getByRole("link", { name: "io.github.someone.vinyl" })).toHaveAttribute("href", "/settings/modules?tab=directory&module=io.github.someone.vinyl");
    await expect(row.getByTestId("theme-requires-warning")).toContainText("Nocturne uses 2 modules that aren’t enabled here.");
    // Sonara's own look for every part: nothing to list.
    await expect(row.getByTestId("theme-parts")).toHaveCount(0);
  });
});

test.describe("an interface-only module from the registry (answered here)", () => {
  test.afterEach(async ({ page }) => {
    await page.unrouteAll({ behavior: "ignoreErrors" });
  });

  test("install Spectrum, grant ui:custom_code and enable it; no service, no connection details", async ({ page }) => {
    await login(page);
    const calls: { method: string; path: string; body: unknown }[] = [];
    const components = [
      { id: "bars", title: "Neon bars", description: "A mirrored waveform that glows.", target: "seek_bar", entry: "bars.html", capabilities: ["playback.state", "track.waveform"], height: 160, permission: null },
      { id: "spectrum", title: "Spectrum", description: "Frequency bars that move with the music.", target: "visualizer", entry: "spectrum.html", capabilities: ["audio.spectrum", "playback.state"], height: 160, permission: null },
    ];
    const permission = { id: "ui:custom_code", description: "Run its own interface code in a sandbox", status: "requested", decided_at: null as string | null };
    const spectrumModule = {
      id: SPECTRUM,
      name: "Spectrum",
      description: "A neon, mirrored waveform seek bar and a spectrum visualizer.",
      author: "Zoey Hart",
      license: "MIT",
      homepage: null,
      repository: null,
      version: "1.0.0",
      update_available: null,
      runtime: "static",
      entrypoint: null,
      manifest_url: "https://raw.githubusercontent.com/Open-Sonara/Sonara-Modules/main/spectrum/releases/1.0.0/manifest.json",
      capabilities: [{ id: "ui_extension", interface: "Adds to the web interface" }],
      status: "registered",
      official: true,
      health: "healthy",
      health_checked_at: null,
      health_detail: null,
      last_error: null,
      permissions: [permission],
      events: [],
      warnings: [],
      problems: [],
      enabled_at: null as string | null,
      created_at: "2026-11-28T10:00:00Z",
      updated_at: "2026-11-28T10:00:00Z",
      config_schema: {},
      config: {},
      frontend: { components },
      provider: null,
      versions: [],
      assets: { declared: 6, stored: 0, version: null as string | null, error: null, source: "https://raw.githubusercontent.com/Open-Sonara/Sonara-Modules/main/spectrum/releases/1.0.0/assets/", allowed: false },
    };
    await page.route("**/api/v1/modules/registry", (route) =>
      json(route, {
        configured: true,
        server_version: "1.0.0",
        directories: [{ kind: "registry", configured: true, url: "https://example.org/registry.json", name: "Sonara registry", verified: true, signature_required: true, fetched_at: "2026-11-28T09:00:00Z", error: null, module_count: 1, theme_count: 1, template_count: 0, skipped: [] }],
        modules: [entry({ id: SPECTRUM, name: "Spectrum", description: "A neon seek bar and a spectrum visualizer.", categories: ["ui_extension"], releases: [release("1.0.0")], latest: "1.0.0", latest_compatible: "1.0.0" })],
      }),
    );
    await page.route(/\/api\/v1\/modules\/registry\/[^/]+\/preview/, (route) => {
      calls.push({ method: "GET", path: new URL(route.request().url()).pathname + new URL(route.request().url()).search, body: null });
      return json(route, {
        manifest: { id: SPECTRUM, name: "Spectrum", version: "1.0.0", runtime: "static", frontend: { components } },
        compatible: true,
        problems: [],
        warnings: [],
        permissions: [{ id: "ui:custom_code", description: "Run its own interface code in a sandbox" }],
        capabilities: [{ id: "ui_extension", interface: "Adds to the web interface" }],
        events: [],
        id: SPECTRUM,
        version: "1.0.0",
        directory: "registry",
        official: true,
        manifest_sha256: "c".repeat(64),
        signature_checked: true,
      });
    });
    await page.route(/\/api\/v1\/modules\/registry\/[^/]+\/install$/, (route) => {
      calls.push({ method: "POST", path: "install", body: route.request().postDataJSON() });
      return json(route, { action: "installed", module: spectrumModule });
    });
    // The module itself, as the server would answer once it's registered.
    await page.route(/\/api\/v1\/modules\/io\.github\.open-sonara\.spectrum(\/[a-z]+)?$/, (route) => {
      const path = new URL(route.request().url()).pathname.split(`/${SPECTRUM}`)[1] ?? "";
      const method = route.request().method();
      if (method === "GET" && path === "") return json(route, spectrumModule);
      if (method === "POST" && path === "/permissions") {
        const body = route.request().postDataJSON() as { grant: string[]; deny: string[] };
        calls.push({ method, path, body });
        permission.status = body.grant.includes("ui:custom_code") ? "granted" : "denied";
        permission.decided_at = "2026-11-28T10:01:00Z";
        spectrumModule.assets.allowed = permission.status === "granted";
        return json(route, spectrumModule);
      }
      if (method === "POST" && path === "/enable") {
        calls.push({ method, path, body: null });
        spectrumModule.status = "enabled";
        spectrumModule.enabled_at = "2026-11-28T10:02:00Z";
        spectrumModule.assets = { ...spectrumModule.assets, stored: 6, version: "1.0.0" };
        return json(route, { module: spectrumModule, warning: null });
      }
      if (method === "POST" && path === "/reload") {
        calls.push({ method, path, body: null });
        return json(route, { health: "healthy", warning: null, update_available: null });
      }
      return json(route, { error: { code: "not_found", message: "Not mocked.", details: null, request_id: "x" } }, 404);
    });

    await page.goto("/settings/modules?tab=directory");
    const spectrum = page.getByTestId("directory-entry").filter({ hasText: "Spectrum" });
    await spectrum.getByTestId("directory-install").click();
    const dialog = page.getByTestId("install-module");
    await expect(dialog.getByTestId("install-static")).toContainText("Spectrum is interface only: there’s no service to run.");
    await expect(dialog).not.toContainText("Sonara doesn’t run containers");
    await expect(dialog.getByTestId("install-permissions")).toContainText("ui:custom_code");
    await expect(dialog.getByTestId("permission-explanation")).toContainText("runs in people’s browsers in a sandbox without network access, from the files listed in its manifest");
    expect(calls[0].path).toContain("directory=registry");
    await dialog.getByRole("button", { name: "Install" }).click();
    await expect(page).toHaveURL(new RegExp(`/settings/modules/${SPECTRUM.replace(/\./g, "\\.")}$`));
    expect(calls.find((c) => c.path === "install")?.body).toEqual({ directory: "registry" });

    // The module page: no service, so no entrypoint and no connection details.
    const header = page.getByTestId("module-page");
    await expect(header).toContainText("No service");
    await expect(page.getByTestId("module-static")).toContainText("Interface only: there’s no service to run");
    await expect(page.getByText("Runs at")).toHaveCount(0);
    await expect(page.getByRole("tab", { name: "Connection" })).toHaveCount(0);
    await expect(page.getByRole("tab", { name: "Deliveries" })).toHaveCount(0);
    const custom = page.getByTestId("module-components");
    await expect(custom.getByTestId("module-component")).toHaveCount(2);
    await expect(custom.getByTestId("module-component").first()).toContainText("Neon bars");
    await expect(custom.getByTestId("module-component").first()).toContainText("Seek bar");
    await expect(custom.getByTestId("module-assets")).toContainText("0 of 6 here");
    await expect(custom.getByTestId("module-assets-state")).toContainText("the permission for them (ui:custom_code, or visualizer:extend for presets) isn’t granted");
    await expect(page.getByTestId("enable-reason")).toContainText("Grant or deny every requested permission first (1 left).");

    // Grant ui:custom_code (explained plainly), then enable.
    await page.getByRole("tab", { name: /Permissions/ }).click();
    await expect(page.getByTestId("module-permission").getByTestId("permission-explanation")).toContainText("sandbox without network access");
    await page.getByRole("button", { name: "Grant ui:custom_code" }).click();
    await expect(page.getByTestId("module-permission")).toContainText("Granted");
    expect(calls.find((c) => c.path === "/permissions")?.body).toEqual({ grant: ["ui:custom_code"], deny: [] });
    await page.getByTestId("module-enable").click();
    await expect(page.getByText("Spectrum is enabled.")).toBeVisible();
    await page.getByRole("tab", { name: "Overview" }).click();
    await expect(custom.getByTestId("module-assets-state")).toContainText("All 6 files are here and checked.");
    await expect(custom.getByTestId("module-assets")).toContainText("1.0.0");
    await custom.getByTestId("module-assets-reload").click();
    await expect(custom.getByText("Reloaded.")).toBeVisible();
    expect(calls.map((c) => `${c.method} ${c.path.split("?")[0]}`)).toEqual([
      `GET /api/v1/modules/registry/${SPECTRUM}/preview`,
      "POST install",
      "POST /permissions",
      "POST /enable",
      "POST /reload",
    ]);
  });
});
