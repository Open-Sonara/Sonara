import { beforeEach, describe, expect, it, vi } from "vitest";
import { migrationKeys } from "./api";
import { connectionSummary, serverKeys, serversApi, type StreamingConnection } from "./servers";

const calls: { method: string; path: string; body?: unknown }[] = [];
vi.mock("@/lib/api/client", () => ({
  api: {
    get: (path: string) => {
      calls.push({ method: "get", path });
      return Promise.resolve({});
    },
    post: (path: string, body?: unknown) => {
      calls.push({ method: "post", path, ...(body !== undefined ? { body } : {}) });
      return Promise.resolve({});
    },
  },
}));

beforeEach(() => {
  calls.length = 0;
});

const base: StreamingConnection = {
  configured: true,
  connected: true,
  status: "connected",
  provider_account_id: "8c2f1f8e-2c7e-4c55-9a59-0d6f9f0b1a11",
  display_name: "Listener",
  library_access: false,
  missing_scopes: ["user-library-read"],
};

describe("server and streaming sources client", () => {
  it("calls the MS routes with ids encoded", async () => {
    const source = "4f6b7c1e-0000-4000-8000-000000000001";
    await serversApi.users(source);
    await serversApi.connections();
    await serversApi.authorize("spotify");
    await serversApi.authorize("tidal");
    await serversApi.startPlexPin(source);
    await serversApi.checkPlexPin(source, "a b");
    expect(calls).toEqual([
      { method: "get", path: `/migration/sources/${source}/users` },
      { method: "get", path: "/migration/connections" },
      { method: "post", path: "/migration/connections/spotify/authorize" },
      { method: "post", path: "/migration/connections/tidal/authorize" },
      { method: "post", path: `/migration/sources/${source}/plex/pin` },
      { method: "post", path: `/migration/sources/${source}/plex/pin/a%20b` },
    ]);
  });

  it("keeps its query keys under the Migration root so real-time resyncs reach them", () => {
    expect(serverKeys.connections.slice(0, 1)).toEqual([...migrationKeys.all]);
    expect(serverKeys.users("s1").slice(0, migrationKeys.source("s1").length)).toEqual([...migrationKeys.source("s1")]);
  });

  it("says what a connection still needs", () => {
    expect(connectionSummary("spotify", { ...base, configured: false })).toMatch(/isn't set up/);
    expect(connectionSummary("tidal", { ...base, connected: false, status: null })).toBe("Connect your TIDAL account to migrate from it.");
    expect(connectionSummary("spotify", { ...base, connected: false, status: "error" })).toMatch(/needs attention \(error\)/);
    expect(connectionSummary("spotify", base)).toMatch(/saved tracks and albums.*allow library access \(playlists already work\)/);
    expect(connectionSummary("tidal", base)).toMatch(/import your favorites/);
    expect(connectionSummary("tidal", { ...base, library_access: true, missing_scopes: [] })).toBe("Connected as Listener, with library access.");
  });
});
