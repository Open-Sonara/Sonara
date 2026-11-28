import { createServer } from "node:http";
import type { AddressInfo } from "node:net";
import { networkInterfaces } from "node:os";
import { expect, type APIRequestContext, type Page } from "@playwright/test";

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

/**
 * Removes a module a test registered. While a module can't be reached, the server currently fails to remove it
 * (its uninstall call errors), so as a fallback the module is first pointed at a throwaway responder on this
 * machine that answers `{}`. That needs the API to reach this machine on a non-loopback address.
 */
export async function removeModule(request: APIRequestContext, id: string, headers: Record<string, string>): Promise<void> {
  const direct = await request.delete(`/api/v1/modules/${encodeURIComponent(id)}?remove_data=true`, { headers });
  if (direct.ok() || direct.status() === 404) return;
  const host = Object.values(networkInterfaces())
    .flat()
    .find((i) => i && i.family === "IPv4" && !i.internal)?.address;
  if (!host) return;
  const server = createServer((req, res) => {
    req.resume();
    req.on("end", () => {
      res.writeHead(200, { "Content-Type": "application/json" });
      res.end(req.url?.endsWith("/health") ? '{"status":"ok"}' : "{}");
    });
  });
  await new Promise<void>((resolve) => server.listen(0, host, resolve));
  try {
    const port = (server.address() as AddressInfo).port;
    const m = (await (await request.get(`/api/v1/modules/${encodeURIComponent(id)}`)).json()) as {
      name: string;
      version: string;
      capabilities: { id: string }[];
      permissions: { id: string }[];
      events: string[];
    };
    const [major, minor, patch] = m.version.split(".").map(Number);
    await request.post(`/api/v1/modules/${encodeURIComponent(id)}/update`, {
      data: {
        manifest: {
          id,
          name: m.name,
          version: `${major}.${minor}.${patch + 1}`,
          sonara_api_version: "1",
          runtime: "container",
          capabilities: m.capabilities.map((c) => c.id),
          permissions: m.permissions.map((p) => p.id),
          events: m.events,
          entrypoint: `http://${host}:${port}`,
        },
      },
      headers,
    });
    await request.delete(`/api/v1/modules/${encodeURIComponent(id)}?remove_data=true`, { headers });
  } finally {
    server.close();
  }
}
