import { expect, test, type Page } from "@playwright/test";
import { ADMIN, login, unique } from "./helpers";

/**
 * Phase 26: demo mode. The shared stack isn't a demo server, so `GET /auth/demo` is mocked on the sign-in page and
 * `GET /auth/me` gets a guest's `features.demo` added to the real answer (the session is the real e2e admin's, so
 * nothing a guest would create is left behind, and "End demo" is answered locally instead of signing the admin out).
 */

/** A guest's `features` (as GET /auth/me and, since the backend follow-up, every session response give them). */
const guestFeatures = (base: Record<string, unknown> | undefined, expiresAt: Date) => ({ ...base, offline_downloads: false, demo: { guest: true, expires_at: expiresAt.toISOString(), guest_hours: 3, restricted: RESTRICTED } });

const RESTRICTED = {
  uploads: "Uploading files (playlist covers)",
  file_downloads: "Offline downloads (streaming works) and file locations in playlist exports",
  acquisition: "Finding and requesting music from download sources",
  outbound: "Subscriptions, feeds, YouTube imports and webhooks (addresses Sonara would contact for you)",
  public_sharing: "Sharing playlists with other people, public profiles and widgets",
  account: "Passwords, email, two-step sign-in, linked accounts (Spotify, TIDAL, single sign-on) and API keys",
  paid_services: "Paid recognition services (recognition modules still work)",
  shared_changes: "Changes other people would see (fetching lyrics, original recordings, compilation tracks)",
  automations: "Automations (Sonara Flow): creating, changing and running workflows",
};

async function csrf(page: Page): Promise<string> {
  return (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "";
}

/** Makes the signed-in session look like a demo guest's to the web app. */
async function asGuest(page: Page, expiresAt: Date) {
  await page.route("**/api/v1/auth/me", async (route) => {
    const response = await route.fetch();
    if (!response.ok()) return route.fulfill({ response });
    const body = (await response.json()) as { features?: Record<string, unknown> };
    return route.fulfill({
      response,
      json: { ...body, features: guestFeatures(body.features, expiresAt) },
    });
  });
}

test.describe("demo mode", () => {
  test("the sign-in page offers the demo, shows the server's refusal, and starts a guest session", async ({ page }) => {
    let full = true;
    const expiresAt = new Date(Date.now() + (2 * 60 + 41) * 60_000 + 30_000);
    await page.route("**/api/v1/auth/demo", async (route) => {
      if (route.request().method() === "GET") return route.fulfill({ json: { enabled: true, guest_hours: 3, restricted: RESTRICTED } });
      if (full) return route.fulfill({ status: 503, json: { error: { code: "service_unavailable", message: "The demo is full right now. Try again in a few minutes.", details: null, request_id: "x" } } });
      // A "guest" session: the e2e admin's, signed in below (its cookies are already in this browser).
      // The session response carries the guest's features, as POST /auth/demo's does.
      const login = await page.request.post("/api/v1/auth/login", { data: { username: ADMIN.username, password: ADMIN.password } });
      const session = (await login.json()) as { features?: Record<string, unknown> };
      return route.fulfill({ status: 201, json: { ...session, features: guestFeatures(session.features, expiresAt) } });
    });
    await page.goto("/login?demo=ended");
    await expect(page.getByTestId("demo-ended")).toContainText("Your demo has ended. The temporary account and everything in it were removed.");

    const entry = page.getByTestId("demo-entry");
    const start = entry.getByRole("button", { name: "Try the demo" });
    await expect(start).toBeVisible();
    await expect(entry.getByTestId("demo-hours")).toHaveText("A temporary account for 3 hours; everything you create is removed afterwards.");
    // The usual sign-in form stays below it.
    await expect(page.getByLabel("Username or email")).toBeVisible();

    await start.click();
    await expect(entry.getByRole("alert")).toHaveText("The demo is full right now. Try again in a few minutes.");

    full = false;
    await asGuest(page, expiresAt);
    await start.click();
    await expect(page).not.toHaveURL(/\/login/);
    const banner = page.getByTestId("demo-banner");
    await expect(banner).toBeVisible();
    await expect(banner.getByTestId("demo-banner-text")).toContainText("You’re exploring the Sonara demo. Your account and everything you create are removed at");
    await expect(banner.getByTestId("demo-banner-text")).toContainText("(in 2 h 41 min)");
  });

  test("guests see the banner, what isn't available, and restricted controls switched off with the reason", async ({ page }) => {
    await login(page);
    const headers = { "X-CSRF-Token": await csrf(page) };
    await asGuest(page, new Date(Date.now() + 2 * 3600_000));
    await page.reload();

    const banner = page.getByTestId("demo-banner");
    await expect(banner).toBeVisible();
    await banner.getByRole("button", { name: "Not available in the demo" }).click();
    const list = page.getByTestId("demo-restricted-list");
    for (const description of Object.values(RESTRICTED)) await expect(list.getByText(description, { exact: true })).toBeVisible();
    await page.keyboard.press("Escape");

    // account: password, email, API keys
    await page.goto("/settings/account");
    await expect(page.getByTestId("password-submit")).toBeDisabled();
    await expect(page.getByTestId("password-submit")).toHaveAccessibleDescription("Not available in the demo");
    await page.goto("/settings/profile");
    await expect(page.getByLabel("Email")).toBeDisabled();
    await expect(page.getByLabel("Display name")).toBeEnabled();

    // outbound and public_sharing on the developer page: event webhooks, widgets; account: API keys
    await page.goto("/settings/developer");
    await expect(page.getByTestId("event-webhook-add")).toBeDisabled();
    await expect(page.getByRole("button", { name: "New API key" })).toBeDisabled();
    await expect(page.getByRole("button", { name: "New widget" })).toBeDisabled();
    await page.goto("/settings/notifications");
    await expect(page.getByTestId("webhook-add")).toBeDisabled();
    await page.goto("/settings/privacy");
    await expect(page.getByTestId("public-profile")).toBeVisible();
    await expect(page.getByLabel("Public handle")).toBeDisabled();

    // public_sharing and file_downloads on a playlist of one's own
    const made = await page.request.post("/api/v1/playlists", { data: { name: unique("Demo playlist") }, headers });
    expect(made.ok()).toBeTruthy();
    const playlist = (await made.json()) as { id: string };
    try {
      await page.goto(`/playlists/${playlist.id}`);
      await expect(page.getByTestId("offline-toggle")).toContainText("Not available in the demo");
      await expect(page.getByTestId("offline-toggle").getByRole("switch")).toBeDisabled();
      await page.getByTestId("playlist-share").click();
      const dialog = page.getByTestId("share-dialog");
      await expect(dialog.getByRole("radio", { name: /^Only you/ })).toBeEnabled();
      await expect(dialog.getByRole("radio", { name: /^People you add/ })).toBeDisabled();
      await expect(dialog.getByRole("radio", { name: /^Everyone on this server/ })).toBeDisabled();
      await expect(dialog.getByRole("searchbox")).toBeDisabled();
      await expect(dialog.getByTestId("demo-restricted").first()).toHaveText("Not available in the demo");
      await page.keyboard.press("Escape");
    } finally {
      await page.request.delete(`/api/v1/playlists/${playlist.id}`, { headers });
    }

    // "End demo": signing out (answered here, so the e2e admin's session isn't touched) leads to the note.
    await page.route("**/api/v1/auth/logout", (route) => route.fulfill({ status: 204, body: "" }));
    await page.goto("/");
    await page.getByTestId("demo-end").click();
    await page.getByRole("alertdialog").getByRole("button", { name: "End demo" }).click();
    await expect(page).toHaveURL(/\/login\?demo=ended/);
    await expect(page.getByTestId("demo-ended")).toBeVisible();
  });

  test("a 403 demo_restricted shows the server's message once, in a toast", async ({ page }) => {
    const message = "Not available in the demo: Uploading files (playlist covers).";
    await login(page);
    await asGuest(page, new Date(Date.now() + 2 * 3600_000));
    // Refused here only: the real preferences are never changed.
    await page.route("**/api/v1/me/preferences", (route) =>
      route.request().method() === "PUT"
        ? route.fulfill({ status: 403, json: { error: { code: "demo_restricted", message, details: { feature: "uploads" }, request_id: "x" } } })
        : route.fallback(),
    );
    await page.goto("/settings/playback");
    // Offline listening on this page is a restricted feature too.
    await expect(page.getByText("Not available in the demo", { exact: true }).first()).toBeVisible();
    const standard = page.locator("#local-quality-standard");
    const pick = (await standard.getAttribute("aria-checked")) === "true" ? page.locator("#local-quality-high") : standard;
    await pick.click();
    // The streaming quality form's own Save (the page has others).
    await page.locator("form").filter({ has: page.locator("#local-quality-standard") }).getByRole("button", { name: "Save", exact: true }).click();
    await expect(page.getByText(message)).toHaveCount(1);
    await expect(page.getByText(message)).toBeVisible();
  });
});
