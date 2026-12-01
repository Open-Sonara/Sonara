import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Route } from "@playwright/test";
import { login } from "./helpers";

/**
 * Phase 34: Storage → Streaming (local networks and stored streaming variants) and the remote streaming quality in
 * Settings → Playback. The variants API is answered here so nothing is queued on the server; the settings group is the
 * real one and is put back as it was.
 */

const json = (route: Route, body: unknown, status = 200) => route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });

const OVERVIEW = {
  enabled: false,
  made_today: 0,
  daily_limit: 500,
  profiles: [
    { key: "remote_opus_128", label: "Remote Opus 128", enabled: true, quality: "standard", encoding_key: "opus-128-48000-2-1a2b3c4d", counts: { present: 12, pending: 3 }, stored_bytes: 48_000_000 },
    { key: "data_saver_opus_64", label: "Data saver Opus 64", enabled: true, quality: "data_saver", encoding_key: "opus-64-48000-2-5e6f7a8b", counts: {}, stored_bytes: 0 },
  ],
};

test.describe("streaming settings", () => {
  test("local networks, where this browser is, and variant profiles", async ({ page }) => {
    await login(page);
    await page.route("**/api/v1/storage/variants", (route) => json(route, OVERVIEW));
    await page.route("**/api/v1/storage/network", (route) => json(route, { network: "local", client_ip: "192.168.1.20" }));
    await page.goto("/settings/storage/streaming");
    await expect(page.getByRole("heading", { name: "Streaming", level: 2 })).toBeVisible();
    const networks = page.getByLabel("Networks", { exact: true });
    await expect(networks).toHaveValue(/192\.168\.0\.0\/16/);
    await expect(page.getByTestId("this-browser-network")).toContainText("counts as local (192.168.1.20)");
    // Off by default; the profiles are there to start from
    await expect(page.getByRole("switch", { name: /Use stored variants/ })).not.toBeChecked();
    const profiles = page.getByTestId("variant-profile");
    await expect(profiles).toHaveCount(2);
    await expect(profiles.first()).toContainText("12 stored · 3 waiting");
    await expect(profiles.first().getByRole("button", { name: "Make for the whole library" })).toBeDisabled();
    // A bad network is caught before saving
    await networks.fill("192.168.0.0/16\nmy wifi");
    await page.getByRole("button", { name: "Save changes" }).click();
    await expect(page.getByText(/Not a network: my wifi/)).toBeVisible();
    const results = await new AxeBuilder({ page }).analyze();
    expect(results.violations).toEqual([]);
  });

  test("a remote connection quality in playback settings", async ({ page }) => {
    await login(page);
    await page.goto("/settings/playback");
    const remote = page.getByTestId("remote-quality");
    await expect(remote.getByRole("radio", { name: /Same as above/ })).toBeChecked();
    await remote.getByRole("radio", { name: /Data saver/ }).click();
    await expect(page.getByRole("radio", { name: /Lossless only/ }).first()).toBeVisible();
    const results = await new AxeBuilder({ page }).include("form").analyze();
    expect(results.violations).toEqual([]);
  });
});
