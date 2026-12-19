import { expect, type APIRequestContext, type APIResponse, type Page } from "@playwright/test";

export const ADMIN = {
  username: process.env.E2E_ADMIN_USERNAME ?? "e2e-admin",
  password: process.env.E2E_ADMIN_PASSWORD ?? "e2e correct horse battery",
  displayName: process.env.E2E_ADMIN_DISPLAY_NAME ?? "E2E Admin",
};

/** A short unique suffix so re-runs against the same server don't collide. */
export function unique(prefix: string): string {
  return `${prefix}-${Date.now().toString(36)}${Math.floor(Math.random() * 1e4).toString(36)}`.toLowerCase();
}

export async function setupStatus(request: APIRequestContext) {
  const response = await request.get("/api/v1/setup/status");
  expect(response.ok(), "GET /api/v1/setup/status should succeed").toBeTruthy();
  return (await response.json()) as { completed: boolean; admin_exists: boolean; requires_setup_token: boolean };
}

/** Signs in through the login form and waits for the app shell. */
export async function login(page: Page, username = ADMIN.username, password = ADMIN.password) {
  await page.goto("/login");
  await page.getByLabel("Username or email").fill(username);
  await page.getByLabel("Password", { exact: true }).fill(password);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("heading", { level: 1, name: /(Good (morning|afternoon|evening)|Up late|Welcome), / })).toBeVisible();
}

export async function signOut(page: Page) {
  await page.getByTestId("user-menu-trigger").click();
  await page.getByRole("menuitem", { name: "Sign out" }).click();
  await expect(page).toHaveURL(/\/login/);
}

/**
 * Closes the side panel in the layout the server keeps: the next test opens Sonara as it left it, and on a tablet an
 * open panel lies over the whole page.
 */
export async function closeSidePanel(page: Page) {
  const token = (await page.context().cookies()).find((c) => c.name === "sonara_csrf")?.value ?? "";
  const response = await page.request.patch("/api/v1/me/workspace/layout", { data: { right: { open: false } }, headers: { "X-CSRF-Token": token } });
  expect(response.ok(), "PATCH /api/v1/me/workspace/layout should succeed").toBeTruthy();
}

/**
 * Waits until the library has at least `minTracks` tracks (the wizard's
 * library folder is scanned in the background). Returns the count reached.
 */
export async function waitForLibrary(request: APIRequestContext, minTracks = 2, timeoutMs = 90_000): Promise<number> {
  const deadline = Date.now() + timeoutMs;
  let tracks = 0;
  while (Date.now() < deadline) {
    const response = await request.get("/api/v1/library/stats");
    if (response.ok()) {
      tracks = ((await response.json()) as { tracks: number }).tracks;
      if (tracks >= minTracks) return tracks;
    }
    await new Promise((resolve) => setTimeout(resolve, 1500));
  }
  return tracks;
}

interface AlbumSummary {
  id: string;
  title: string;
  track_count: number;
}

/** An album with at least `minTracks` tracks, found through the API. */
export async function findAlbum(request: APIRequestContext, minTracks = 1): Promise<AlbumSummary | null> {
  const response = await request.get("/api/v1/albums?sort=title&limit=100");
  if (!response.ok()) return null;
  const { items } = (await response.json()) as { items: AlbumSummary[] };
  return items.find((a) => a.track_count >= minTracks) ?? null;
}

/** "Title by Artist" → "Title" from a track row's accessible name. */
export function titleFromRowLabel(label: string | null): string {
  return (label ?? "").split(" by ")[0];
}

/** Removes a module a test registered (and the data Sonara kept for it). */
export async function removeModule(request: APIRequestContext, id: string, headers: Record<string, string>): Promise<void> {
  await request.delete(`/api/v1/modules/${encodeURIComponent(id)}?remove_data=true`, { headers });
}

/**
 * Deletes an account through the admin API. Sonara Vault (Phase 40) backs up the database first when there's no recent
 * restore point and answers `409 protection_pending` meanwhile; like the web client, this sends the request again until
 * the protection is made (about three minutes at most), then returns the last answer.
 */
export async function deleteUserAccount(request: APIRequestContext, id: string, headers: Record<string, string>): Promise<APIResponse> {
  const deadline = Date.now() + 180_000;
  for (;;) {
    const response = await request.delete(`/api/v1/users/${id}`, { headers, timeout: 60_000 });
    if (response.status() !== 409 || Date.now() > deadline) return response;
    const body = (await response.json().catch(() => null)) as { error?: { code?: string } } | null;
    if (body?.error?.code !== "protection_pending") return response;
    await new Promise((resolve) => setTimeout(resolve, 2000));
  }
}
