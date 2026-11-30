import { defineConfig, devices } from "@playwright/test";

/**
 * End-to-end tests run against a real Sonara deployment (gateway or `pnpm dev`
 * with the API behind it). They are not part of `pnpm test`.
 *
 *   E2E_BASE_URL=http://localhost:8080 pnpm e2e
 *
 * The "setup" project completes the first-run wizard on a fresh server and
 * must run first; the others depend on it and reuse the administrator it
 * creates (E2E_ADMIN_USERNAME / E2E_ADMIN_PASSWORD).
 */
const baseURL = process.env.E2E_BASE_URL ?? "http://localhost:3000";

export default defineConfig({
  testDir: "./e2e",
  // Removes the Connect devices the run's browsers registered (see e2e/global-setup.ts).
  globalSetup: "./e2e/global-setup.ts",
  fullyParallel: false,
  workers: 1,
  forbidOnly: Boolean(process.env.CI),
  retries: process.env.CI ? 1 : 0,
  reporter: process.env.CI ? [["github"], ["html", { open: "never" }]] : "list",
  timeout: 60_000,
  expect: { timeout: 10_000 },
  use: {
    baseURL,
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
  },
  projects: [
    {
      name: "setup",
      testMatch: /setup-wizard\.spec\.ts/,
      use: { ...devices["Desktop Chrome"] },
    },
    {
      name: "desktop",
      testMatch: /(auth|admin|activity|library|playlists|imports|downloads|subscriptions|integrations|metadata|review|smart|discovery|lyrics|connect|sharing|stats|security|administration|a11y|offline|operations|recognition|inbox|rewind|developer|services|videos|workspace|versions|modules|compilations|external-discovery|module-directory|microphone|themes|customize|module-components|theme-registry|demo|player-bar|flow|flow-runs|flow-logic|flow-ecosystem|service-keys|storage-settings|storage-ops)\.spec\.ts/,
      dependencies: ["setup"],
      use: { ...devices["Desktop Chrome"] },
    },
    {
      name: "mobile",
      testMatch: /(mobile-layout|layout-regression)\.spec\.ts/,
      dependencies: ["setup"],
      use: {
        ...devices["Desktop Chrome"],
        viewport: { width: 390, height: 844 },
        deviceScaleFactor: 3,
        isMobile: true,
        hasTouch: true,
      },
    },
  ],
});
