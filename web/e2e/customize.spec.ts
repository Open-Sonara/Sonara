import { expect, test, type Page, type Route } from "@playwright/test";
import { findAlbum, login, removeModule, unique } from "./helpers";

/**
 * Phase 26: themes choose every part's look, and people override single parts. Uploaded themes are installed for
 * real and removed again; the person's preferences are put back afterwards. The Spectrum module (static, custom
 * components) is registered from its published release manifest when the stack can reach it, and removed again.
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
  glow: "#7c3aed",
  waveform_played: "#c4b5fd",
  waveform_rest: "#3a3448",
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

const COMPONENTS = {
  seek_bar: { style: "mirrored", bars: 120, gap: 2 },
  buttons: { shape: "pill" },
  cards: { shadow: "glow", hover: "zoom" },
  typography: { heading_font: "serif", heading_weight: 800 },
  effects: { glow: "soft" },
  headers: { style: "gradient" },
};

const SPECTRUM = "io.github.open-sonara.spectrum";
const SPECTRUM_MANIFEST = "https://raw.githubusercontent.com/Open-Sonara/Sonara-Modules/main/spectrum/releases/1.0.0/manifest.json";

type Prefs = Record<string, unknown> & { theme: string; theme_id?: string | null; preferences: Record<string, unknown> };

async function readPrefs(page: Page): Promise<Prefs> {
  return (await (await page.request.get("/api/v1/me/preferences")).json()) as Prefs;
}

async function restorePrefs(page: Page, before: Prefs, headers: Record<string, string>) {
  await page.request.put("/api/v1/me/preferences", { data: { ...before, theme_id: before.theme_id ?? null }, headers });
}

const attr = (page: Page, name: string) => page.evaluate((n) => document.documentElement.getAttribute(n), name);

test.describe("customize everything", () => {
  test.beforeEach(async ({ page }) => {
    await login(page);
  });
  test.afterEach(async ({ page }) => {
    await page.unrouteAll({ behavior: "ignoreErrors" });
  });

  test("a theme's components change every part at once; a person's override wins; Reset all restores the theme", async ({ page }) => {
    test.setTimeout(120_000);
    const headers = { "X-CSRF-Token": await csrf(page) };
    const id = `io.github.e2e.${unique("parts")}`;
    const name = `E2E Parts ${id.slice(-5)}`;
    const before = await readPrefs(page);
    const album = await findAlbum(page.request, 1);
    try {
      const installed = await page.request.post("/api/v1/themes", {
        data: { theme: { id, name, version: "1.0.0", author: "E2E", license: "MIT", description: "Components test.", radius: 12, font: "system", modes: { dark: DARK, light: LIGHT }, components: COMPONENTS } },
        headers,
      });
      expect(installed.status(), await installed.text()).toBe(201);
      const theme = (await installed.json()) as { theme: { components: Record<string, Record<string, unknown>> } };
      // Every part comes back resolved, defaults filled in.
      expect(theme.theme.components.seek_bar).toMatchObject({ style: "mirrored", bars: 120, gap: 2, fallback: "plain" });
      expect(theme.theme.components.player_bar).toMatchObject({ layout: "standard" });

      await page.goto("/settings/appearance");
      await page.getByTestId("theme-choices").locator(`[data-theme-id="${id}"]`).click();
      await expect(page.getByText(`${name} is in use.`)).toBeVisible();

      // Attributes and variables on <html>.
      await expect.poll(() => attr(page, "data-buttons-shape")).toBe("pill");
      expect(await attr(page, "data-cards-shadow")).toBe("glow");
      expect(await attr(page, "data-cards-hover")).toBe("zoom");
      expect(await attr(page, "data-heading-font")).toBe("serif");
      expect(await attr(page, "data-heading-weight")).toBe("800");
      expect(await attr(page, "data-glow")).toBe("soft");
      expect(await attr(page, "data-headers")).toBe("gradient");
      expect(await page.evaluate(() => document.documentElement.style.getPropertyValue("--heading-font"))).toContain("serif");
      // …and they really change what's drawn.
      const button = page.getByTestId("customize-reset");
      await expect.poll(() => button.evaluate((el) => getComputedStyle(el).borderRadius)).toBe("9999px");
      const heading = page.getByRole("heading", { level: 1 }).first();
      if (await heading.count()) expect(await heading.evaluate((el) => getComputedStyle(el).fontFamily)).toMatch(/serif/i);

      // Cached for the first paint: the attributes are there right after a reload, before the app loads anything.
      await page.reload();
      expect(await attr(page, "data-buttons-shape")).toBe("pill");

      // The seek bar renders mirrored (the track's waveform answered here).
      if (album) {
        await page.route(/\/api\/v1\/tracks\/[^/]+\/waveform$/, (route) => json(route, { bars: Array.from({ length: 160 }, (_, i) => Math.round(128 + 120 * Math.sin(i / 6))), count: 160, duration_ms: 200_000 }));
        await page.goto(`/albums/${album.id}`);
        await page.getByTestId("collection-play").click();
        const bar = page.getByTestId("player-bar");
        const mirrored = bar.getByTestId("mirrored-seek");
        await expect(mirrored).toBeVisible();
        await expect(mirrored).toHaveAttribute("data-seek-style", "mirrored");
        await expect(mirrored.getByRole("slider", { name: "Seek" })).toHaveAttribute("aria-valuetext", /^\d+:\d\d of \d+:\d\d$/);
        // The album card's artwork glows: the shadow uses the theme's glow color.
        await page.getByRole("button", { name: "Pause" }).first().click().catch(() => undefined);
      }

      // A person's override wins over the theme: square buttons, the dots seek bar.
      await page.goto("/settings/appearance");
      const buttons = page.getByTestId("customize-part-buttons");
      await buttons.getByRole("button", { name: /Buttons/ }).click();
      await buttons.getByTestId("customize-buttons-shape").click();
      await page.getByRole("option", { name: "Square" }).click();
      await expect.poll(() => attr(page, "data-buttons-shape")).toBe("square");
      await expect(buttons).toContainText("1 change");
      await expect.poll(async () => ((await readPrefs(page)).preferences.appearance as { overrides?: Record<string, unknown> } | undefined)?.overrides).toEqual({ buttons: { shape: "square" } });
      // The theme's other choices still apply.
      expect(await attr(page, "data-cards-shadow")).toBe("glow");
      // "Theme default" names the theme's own value.
      await buttons.getByTestId("customize-buttons-shape").click();
      await expect(page.getByRole("option", { name: "Theme default (Pill)" })).toBeVisible();
      await page.keyboard.press("Escape");

      // Reset all: back to the theme.
      await page.getByTestId("customize-reset").click();
      await expect.poll(() => attr(page, "data-buttons-shape")).toBe("pill");
      await expect(page.getByTestId("customize")).not.toContainText("1 change");
      expect(((await readPrefs(page)).preferences.appearance as unknown) ?? null).toBeNull();
    } finally {
      await restorePrefs(page, before, headers);
      await page.request.delete(`/api/v1/themes/${encodeURIComponent(id)}`, { headers });
    }
  });

  test("Sonara's own seek bar is the line; the waveform switch is the seek bar override, and only a real choice is stored", async ({ page }) => {
    const headers = { "X-CSRF-Token": await csrf(page) };
    const before = await readPrefs(page);
    try {
      // Phase 25's default (the switch never touched): Theme default, which is now the line.
      await page.request.put("/api/v1/me/preferences", { data: { ...before, theme_id: null, preferences: { ...before.preferences, waveform_seek: undefined, appearance: undefined } }, headers });
      await page.goto("/settings/appearance");
      const toggle = page.getByRole("switch", { name: "Waveform progress bar" });
      await expect(toggle).toHaveAttribute("aria-checked", "false");
      const seek = page.getByTestId("customize-part-seek_bar");
      await seek.getByRole("button", { name: /Seek bar/ }).click();
      await expect(seek.getByTestId("customize-seek_bar-style")).toContainText("Theme default (Plain bar)");
      await expect(page.getByTestId("player-bar").getByTestId("plain-seek")).toBeVisible();
      // On: an explicit waveform choice.
      await toggle.click();
      await expect(toggle).toHaveAttribute("aria-checked", "true");
      await expect.poll(async () => ((await readPrefs(page)).preferences.appearance as { overrides?: unknown } | undefined)?.overrides).toEqual({ seek_bar: { style: "waveform" } });
      await expect(seek.getByTestId("customize-seek_bar-style")).toContainText("Waveform");
      // Off: back to Theme default (nothing stored), not a plain override.
      await toggle.click();
      await expect(toggle).toHaveAttribute("aria-checked", "false");
      await expect.poll(async () => ((await readPrefs(page)).preferences.appearance as unknown) ?? null).toBeNull();

      // An existing Phase 25 choice (switched off) stays the line, also under a theme with a waveform.
      await page.request.put("/api/v1/me/preferences", { data: { ...before, theme_id: null, preferences: { ...before.preferences, waveform_seek: false, appearance: undefined } }, headers });
      await page.reload();
      await page.getByTestId("customize-part-seek_bar").getByRole("button", { name: /Seek bar/ }).click();
      await expect(page.getByTestId("customize-seek_bar-style")).toContainText("Plain bar");
      await expect(page.getByRole("switch", { name: "Waveform progress bar" })).toHaveAttribute("aria-checked", "false");
    } finally {
      await restorePrefs(page, before, headers);
    }
  });

  test("Spectrum: a static module's components appear in Customize once enabled, and draw in sandboxed frames", async ({ page }) => {
    test.setTimeout(150_000);
    const headers = { "X-CSRF-Token": await csrf(page) };
    const before = await readPrefs(page);
    const existing = await page.request.get(`/api/v1/modules/${SPECTRUM}`);
    test.skip(existing.ok(), "Spectrum is already installed on this server; not touching it.");
    const report = await page.request.post("/api/v1/modules/validate", { data: { manifest_url: SPECTRUM_MANIFEST }, headers });
    test.skip(!report.ok(), "The stack can't download Spectrum's release manifest.");
    const album = await findAlbum(page.request, 1);
    try {
      // Register, review the permission and enable it through the module's page.
      expect((await page.request.post("/api/v1/modules", { data: { manifest_url: SPECTRUM_MANIFEST }, headers })).status()).toBe(201);
      await page.goto(`/settings/modules/${SPECTRUM}`);
      await expect(page.getByText("No service").first()).toBeVisible();
      await expect(page.getByText(/sandbox without network access/).first()).toBeVisible();
      const granted = await page.request.post(`/api/v1/modules/${SPECTRUM}/permissions`, { data: { grant: ["ui:custom_code"], deny: [] }, headers });
      expect(granted.ok()).toBe(true);
      const enabled = await page.request.post(`/api/v1/modules/${SPECTRUM}/enable`, { headers });
      expect(enabled.ok(), await enabled.text()).toBe(true);
      await expect
        .poll(async () => ((await (await page.request.get("/api/v1/modules/extensions")).json()) as { items: { module: { id: string }; components?: { id: string; url?: string }[] }[] }).items.find((e) => e.module.id === SPECTRUM)?.components?.length ?? 0, { timeout: 30_000 })
        .toBe(2);

      // Customize lists the module's seek bar and visualizer.
      await page.goto("/settings/appearance");
      const seek = page.getByTestId("customize-part-seek_bar");
      await seek.getByRole("button", { name: /Seek bar/ }).click();
      await seek.getByTestId("customize-seek_bar-style").click();
      await page.getByRole("option", { name: "Neon bars (Spectrum)" }).click();
      await expect.poll(async () => ((await readPrefs(page)).preferences.appearance as { overrides?: Record<string, unknown> } | undefined)?.overrides).toEqual({ seek_bar: { style: "module", component: `${SPECTRUM}:bars` } });
      const np = page.getByTestId("customize-part-now_playing");
      await np.getByRole("button", { name: /Now Playing/ }).click();
      await np.getByTestId("customize-now_playing-visualizer").click();
      await page.getByRole("option", { name: "Spectrum (Spectrum)" }).click();
      await expect(np).toContainText("1 change");

      // The player's seek bar is the component, in a frame that only runs scripts; Sonara's slider stays on top.
      const bar = page.getByTestId("player-bar");
      const moduleSeek = bar.getByTestId("module-seek");
      await expect(moduleSeek).toBeVisible();
      const frame = moduleSeek.getByTestId("component-frame");
      await expect(frame).toHaveAttribute("sandbox", "allow-scripts");
      await expect(frame).toHaveAttribute("referrerpolicy", "no-referrer");
      await expect(frame).toHaveAttribute("aria-hidden", "true");
      await expect(frame).toHaveAttribute("allow", "");
      await expect(moduleSeek.getByRole("slider", { name: "Seek" })).toBeAttached();
      // The component's page loads from Sonara with the sandbox policy.
      const src = await frame.getAttribute("src");
      const asset = await page.request.get(src!);
      expect(asset.status()).toBe(200);
      expect(asset.headers()["content-security-policy"]).toContain("sandbox allow-scripts");
      expect(asset.headers()["content-security-policy"]).toContain("connect-src 'none'");

      // Now Playing shows the visualizer while something plays (wide enough for the bar's "Now playing view", which a
      // 1280 px window with Connect puts under More).
      await page.setViewportSize({ width: 1440, height: 900 });
      if (album) {
        await page.goto(`/albums/${album.id}`);
        await page.getByTestId("collection-play").click();
        await bar.getByRole("button", { name: "Now playing view" }).click();
        await expect(page.getByTestId("right-panel").getByTestId("visualizer").getByTestId("component-frame")).toHaveAttribute("data-component", `${SPECTRUM}:spectrum`);
        await bar.getByRole("button", { name: "Pause" }).click().catch(() => undefined);
      }

      // With real audio (an album made by server/scripts/demo_library.py), the visualizer gets real frequency bands.
      const albums = ((await (await page.request.get("/api/v1/albums?limit=100")).json()) as { items: { id: string; title: string }[] }).items;
      const real = albums.find((a) => a.title === "Saltwater");
      if (real) {
        await page.goto(`/albums/${real.id}`);
        await page.getByTestId("collection-play").click();
        await expect(bar.getByRole("button", { name: "Pause" })).toBeVisible();
        // The reload may have come before the open panel was saved (layout changes are saved after a short pause).
        const npToggle = bar.getByTestId("player-now-playing-toggle");
        if ((await npToggle.getAttribute("aria-pressed")) !== "true") await npToggle.click();
        await expect(page.getByTestId("right-panel").getByTestId("visualizer").getByTestId("component-frame")).toBeAttached();
        await expect.poll(() => page.frames().some((f) => f.url().includes("spectrum.html")), { timeout: 15_000 }).toBe(true);
        const visualizer = page.frames().find((f) => f.url().includes("spectrum.html"))!;
        await visualizer.evaluate(() => {
          const w = window as unknown as { __peak: number };
          w.__peak = 0;
          window.addEventListener("message", (event) => {
            const data = event.data as { sonara?: number; type?: string; bins?: number[] } | null;
            if (data?.sonara === 1 && data.type === "spectrum" && data.bins) w.__peak = Math.max(w.__peak, ...data.bins);
          });
        });
        await expect.poll(() => visualizer.evaluate(() => (window as unknown as { __peak: number }).__peak), { timeout: 15_000 }).toBeGreaterThan(0);
        await bar.getByRole("button", { name: "Pause" }).click().catch(() => undefined);
      }

      // "Custom components from modules" off: no frames, the built-in look.
      await page.goto("/settings/appearance");
      await page.getByRole("switch", { name: "Custom components from modules" }).click();
      await expect(bar.getByTestId("module-seek")).toHaveCount(0);
      await expect(bar.getByTestId("component-frame")).toHaveCount(0);
    } finally {
      await restorePrefs(page, before, headers);
      await removeModule(page.request, SPECTRUM, headers);
    }
  });
});
