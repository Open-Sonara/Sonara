import { expect, test, type Page } from "@playwright/test";
import { login } from "./helpers";

/**
 * Scrobbling (Settings → Integrations → Scrobbling) as far as it goes without another service: nothing here reaches
 * ListenBrainz or Last.fm. A server of your own can't be faked either, because the server in CI's stack can't reach the
 * machine the tests run on; sending itself is covered by the server's tests with fake services.
 */

const PAGE = "/settings/integrations/scrobbling";
const KEYS = ["lastfm_api_key", "lastfm_api_secret"];

interface ServerSettings {
  enabled: boolean;
  lastfm: boolean;
  listenbrainz: boolean;
  custom_servers: boolean;
  allow_private_networks: boolean;
}

async function csrf(page: Page): Promise<Record<string, string>> {
  return { "X-CSRF-Token": (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "" };
}

async function serverSettings(page: Page): Promise<ServerSettings> {
  const response = await page.request.get("/api/v1/settings/scrobbling");
  expect(response.ok(), "GET /settings/scrobbling").toBeTruthy();
  return (await response.json()) as ServerSettings;
}

test.describe("Scrobbling", () => {
  test("nothing is sent before an account is connected, and addresses on private networks are refused", async ({ page }) => {
    await login(page);
    await page.goto("/settings/integrations");
    await page.getByRole("link", { name: "Open scrobbling" }).click();
    await expect(page).toHaveURL(PAGE);
    await expect(page.getByRole("heading", { level: 2, name: "Scrobbling", exact: true })).toBeVisible();
    await expect(page.getByText("No account connected. Nothing you play is sent anywhere.")).toBeVisible();
    test.skip((await serverSettings(page)).allow_private_networks, "This server allows servers on private networks.");

    const open = page.getByTestId("scrobble-service-custom").getByRole("button", { name: "Connect your own server" });
    await open.click();
    const dialog = page.getByRole("dialog", { name: "Connect your own server" });
    // The page itself refuses what isn't an address.
    await dialog.getByLabel("Address").fill("maloja");
    await dialog.getByRole("button", { name: "Connect", exact: true }).click();
    await expect(dialog.getByText(/Enter the full address/)).toBeVisible();
    await expect(dialog.getByText("Paste the token.")).toBeVisible();
    // The server refuses its own network before it asks anything there.
    await dialog.getByLabel("Address").fill("http://127.0.0.1:9/apis/listenbrainz");
    await dialog.getByLabel("Token or API key").fill("e2e-not-a-token");
    await dialog.getByRole("button", { name: "Connect", exact: true }).click();
    await expect(dialog.getByLabel("Address")).toHaveAttribute("aria-invalid", "true");
    await page.keyboard.press("Escape");
    await expect(dialog).toHaveCount(0);
    await expect(open).toBeFocused();
    await expect(page.getByTestId("scrobble-account")).toHaveCount(0);
  });

  test("Last.fm waits for the server's keys; its sign-in starts there and comes back to the page", async ({ page }) => {
    await login(page);
    const headers = await csrf(page);
    const keys = (await (await page.request.get("/api/v1/settings/service-keys")).json()) as { services: { id: string; fields: { source: string | null }[] }[] };
    test.skip(keys.services.find((s) => s.id === "lastfm")?.fields.some((f) => f.source !== null) ?? true, "This server already has Last.fm keys; they aren't touched.");
    await page.goto(PAGE);
    const lastfm = page.getByTestId("scrobble-service-lastfm");
    await expect(lastfm.getByTestId("scrobble-unavailable")).toContainText("shared secret");
    await expect(lastfm.getByRole("link", { name: "Add them" })).toHaveAttribute("href", "/settings/integrations#service-keys-lastfm");
    try {
      const values = { lastfm_api_key: "0".repeat(32), lastfm_api_secret: "1".repeat(32) };
      const saved = await page.request.put("/api/v1/settings/service-keys", { data: { values }, headers });
      expect(saved.ok(), await saved.text()).toBeTruthy();
      await page.reload();
      // Last.fm's page is answered here, so nothing is asked there.
      await page.route("https://www.last.fm/**", (route) => route.fulfill({ contentType: "text/html", body: "<h1>Allow access?</h1>" }));
      await lastfm.getByRole("button", { name: "Connect Last.fm" }).click();
      await expect(page.getByRole("heading", { name: "Allow access?" })).toBeVisible();
      const asked = new URL(page.url());
      expect(asked.searchParams.get("api_key")).toBe(values.lastfm_api_key);
      const back = new URL(asked.searchParams.get("cb") ?? "");
      expect(back.pathname).toBe("/api/v1/scrobbling/lastfm/callback");
      expect(back.searchParams.get("state")).toBeTruthy();
      expect(page.url()).not.toContain(values.lastfm_api_secret);

      // A way back that this person didn't start connects nothing, and the page says so once.
      await page.goto("/api/v1/scrobbling/lastfm/callback?state=e2e-not-started&token=e2e");
      await expect(page.getByRole("alert").filter({ hasText: "Start again." })).toBeVisible();
      await expect(page).toHaveURL(PAGE);
      await expect(page.getByTestId("scrobble-account")).toHaveCount(0);
    } finally {
      await page.request.put("/api/v1/settings/service-keys", { data: { values: Object.fromEntries(KEYS.map((name) => [name, null])) }, headers });
    }
  });

  test("an administrator turns scrobbling off for the whole server", async ({ page }) => {
    await login(page);
    const headers = await csrf(page);
    const before = await serverSettings(page);
    test.skip(!before.enabled, "Scrobbling is already off on this server.");
    await page.goto(PAGE);
    try {
      const section = page.getByTestId("scrobbling-server");
      await section.getByRole("switch", { name: "Allow scrobbling" }).click();
      await expect(page.getByTestId("scrobbling-off")).toBeVisible();
      await expect(page.getByTestId("scrobble-services")).toHaveCount(0);
      await expect(section.getByRole("switch", { name: "ListenBrainz" })).toBeDisabled();
      expect((await serverSettings(page)).enabled).toBe(false);
      await section.getByRole("switch", { name: "Allow scrobbling" }).click();
      await expect(page.getByTestId("scrobble-services")).toBeVisible();
    } finally {
      await page.request.put("/api/v1/settings/scrobbling", { data: before, headers });
    }
  });
});
