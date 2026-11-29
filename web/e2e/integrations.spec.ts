import { expect, test, type Page } from "@playwright/test";
import { login, unique } from "./helpers";

const VALID_CLIENT_ID = "0123456789abcdef0123456789abcdef";

/** Clears the Spotify app settings so the shared stack is left unconfigured. Never talks to Spotify. */
async function resetSpotifySettings(page: Page) {
  const csrf = (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value;
  if (!csrf) return;
  await page.request.put("/api/v1/settings/integrations", {
    data: { spotify_client_id: null, spotify_redirect_uri: null },
    headers: { "X-CSRF-Token": csrf },
  });
}

/** Spotify's settings (the app, your account, your playlists) open from its row under Music services. */
async function openSpotifySettings(page: Page) {
  await page.getByTestId("music-services").getByRole("button", { name: "Spotify settings" }).click();
  await expect(page.getByTestId("service-settings").getByRole("heading", { name: "Spotify settings" })).toBeVisible();
}

test.describe("integrations", () => {
  test.afterEach(async ({ page }) => {
    await resetSpotifySettings(page);
  });

  test("admin sets up the Spotify app and a user sees Connect", async ({ page, browser }) => {
    await login(page);
    await resetSpotifySettings(page);
    await page.goto("/settings/integrations");
    await expect(page.getByRole("heading", { name: "Integrations", exact: true })).toBeVisible();

    // The other integrations show their real status (LRCLIB is free and keyless, so it is on by default).
    await expect(
      page.getByRole("listitem").filter({ hasText: "LRCLIB" }).getByText("Configured", { exact: true }),
    ).toBeVisible();
    // Spotify's settings sit behind its row's Settings button. Unconfigured: honest message, no Connect button.
    await expect(page.locator("#spotify-account")).toHaveCount(0);
    await openSpotifySettings(page);
    const account = page.locator("#spotify-account");
    await expect(account.getByTestId("spotify-account-state")).toContainText("Spotify isn’t set up yet");
    await expect(account.getByRole("button", { name: /Connect Spotify/ })).toHaveCount(0);

    // An invalid client ID is rejected.
    const app = page.locator("#spotify-app");
    await expect(app.getByTestId("spotify-app-status")).toHaveText("Not set up");
    await app.getByLabel("Client ID").fill("not-a-client-id");
    await app.getByRole("button", { name: "Save" }).click();
    await expect(app.getByText(/32 hexadecimal characters/)).toBeVisible();

    // A valid one is saved; the redirect URI to register appears and Connect becomes available.
    await app.getByLabel("Client ID").fill(VALID_CLIENT_ID);
    await app.getByRole("button", { name: "Save" }).click();
    await expect(page.getByText("Integration settings saved")).toBeVisible();
    await expect(app.getByTestId("spotify-app-status")).toHaveText("Set up — users can connect");
    await expect(app.getByTestId("spotify-redirect-uri")).toContainText("/api/v1/integrations/spotify/callback");
    await expect(account.getByRole("button", { name: "Connect Spotify" })).toBeVisible();

    // The paste-the-address fallback validates locally and reports the server's answer for an unknown sign-in.
    await account.getByRole("button", { name: /didn’t load/ }).click();
    const address = account.getByLabel("Address of the page that didn’t load");
    await address.fill("http://127.0.0.1:8080/api/v1/integrations/spotify/callback");
    await account.getByRole("button", { name: "Finish connecting" }).click();
    await expect(account.getByText(/doesn’t contain Spotify’s sign-in details/)).toBeVisible();
    await address.fill("http://127.0.0.1:8080/api/v1/integrations/spotify/callback?code=e2e&state=e2e-unknown-state");
    await account.getByRole("button", { name: "Finish connecting" }).click();
    await expect(account.getByRole("alert").filter({ hasText: /expired|unknown|Start again/i })).toBeVisible();

    // The OAuth callback's error redirect opens Spotify's settings with the reason, once, and the query string is removed.
    await page.goto("/settings/integrations?spotify=error&message=access_denied");
    await expect(account.getByText("Spotify didn’t connect: access_denied")).toBeVisible();
    await expect(page).toHaveURL(/\/settings\/integrations$/);
    // Links from other pages open the settings too.
    await page.goto("/settings/integrations?settings=spotify");
    await expect(account.getByRole("button", { name: "Connect Spotify" })).toBeVisible();
    await expect(page).toHaveURL(/\/settings\/integrations$/);

    // A regular user sees Connect, but not the Spotify app settings.
    const username = unique("e2e-spotify");
    await page.goto("/settings/users");
    await page.getByRole("button", { name: "Create user" }).click();
    const dialog = page.getByRole("dialog", { name: "Create a user" });
    await dialog.getByLabel("Username").fill(username);
    await dialog.getByLabel(/Display name/).fill("E2E Spotify Listener");
    await dialog.getByLabel("Initial password").fill("listener password 123");
    await dialog.getByRole("button", { name: "Create user" }).click();
    await expect(dialog).toBeHidden();

    const listener = await browser.newContext();
    const listenerPage = await listener.newPage();
    await login(listenerPage, username, "listener password 123");
    await listenerPage.goto("/settings/integrations");
    await expect(listenerPage.getByRole("link", { name: "Integrations" }).first()).toBeVisible();
    await openSpotifySettings(listenerPage);
    await expect(listenerPage.locator("#spotify-account").getByRole("button", { name: "Connect Spotify" })).toBeVisible();
    await expect(listenerPage.locator("#spotify-app")).toHaveCount(0);
    await listener.close();

    // Remove the listener so repeated runs don't pile users up.
    const csrf = (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "";
    const found = (await (await page.request.get(`/api/v1/users?q=${encodeURIComponent(username)}`)).json()) as { items: { id: string; username: string }[] };
    for (const user of found.items.filter((u) => u.username === username)) {
      expect((await page.request.delete(`/api/v1/users/${user.id}`, { headers: { "X-CSRF-Token": csrf } })).status()).toBe(204);
    }
  });
});
