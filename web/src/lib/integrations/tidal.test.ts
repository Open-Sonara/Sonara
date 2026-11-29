import { describe, expect, it } from "vitest";
import { ApiError } from "@/lib/api/errors";
import { tidalAccountState, tidalCallbackResult, tidalErrorMessage, tidalPlaylistMeta, validateTidalCallback, validateTidalRedirect } from "./tidal";

const params = (query: string) => new URLSearchParams(query);

describe("TIDAL connection", () => {
  it("reads the callback's return to Settings → Integrations", () => {
    expect(tidalCallbackResult(params("tidal=connected"))).toEqual({ kind: "connected" });
    expect(tidalCallbackResult(params("tidal=error&message=Access%20denied"))).toEqual({ kind: "error", message: "Access denied" });
    expect(tidalCallbackResult(params("tidal=error"))).toMatchObject({ kind: "error" });
    expect(tidalCallbackResult(params("spotify=connected"))).toBeNull();
    expect(tidalCallbackResult(params(""))).toBeNull();
  });

  it("knows whether the server is set up and the person connected", () => {
    const account = { display_name: "Zoe", external_user_id: "1", status: "connected", last_error: null };
    expect(tidalAccountState({ configured: false, connected: false, account: null })).toBe("not_configured");
    expect(tidalAccountState({ configured: true, connected: false, account: null })).toBe("disconnected");
    expect(tidalAccountState({ configured: true, connected: true, account })).toBe("connected");
    expect(tidalAccountState({ configured: true, connected: false, account: { ...account, status: "expired" } })).toBe("expired");
  });

  it("checks the pasted address of the page TIDAL opened", () => {
    expect(validateTidalCallback("")).toMatch(/Paste the address/);
    expect(validateTidalCallback("not a link")).toMatch(/full address/);
    expect(validateTidalCallback("ftp://x/callback?code=1&state=2")).toMatch(/full address/);
    expect(validateTidalCallback("http://127.0.0.1:8080/api/v1/integrations/tidal/callback?state=abc")).toMatch(/sign-in details/);
    expect(validateTidalCallback("http://127.0.0.1:8080/api/v1/integrations/tidal/callback?code=xyz&state=abc")).toBeNull();
    expect(validateTidalCallback("https://music.example/api/v1/integrations/tidal/callback?error=access_denied&state=abc")).toBeNull();
  });

  it("shows the backend's explanation, and describes playlists", () => {
    const error = new ApiError({ status: 422, code: "validation_error", message: "Invalid input.", details: { fields: { tidal: ["connect your TIDAL account first"] } } });
    expect(tidalErrorMessage(error, "fallback")).toBe("Connect your TIDAL account first");
    expect(tidalErrorMessage(null, "fallback")).toBe("fallback");
    expect(tidalPlaylistMeta({ track_count: 12, description: "Road trip songs" })).toBe("12 tracks · Road trip songs");
    expect(tidalPlaylistMeta({ track_count: 1, description: " " })).toBe("1 track");
    expect(tidalPlaylistMeta({ track_count: null, description: "" })).toBe("");
  });
});

describe("validateTidalRedirect", () => {
  it("accepts empty (the default), https and loopback addresses, like the server", () => {
    expect(validateTidalRedirect("")).toBeNull();
    expect(validateTidalRedirect("https://music.example.com/api/v1/integrations/tidal/callback")).toBeNull();
    expect(validateTidalRedirect("http://127.0.0.1:8080/api/v1/integrations/tidal/callback")).toBeNull();
    expect(validateTidalRedirect("http://[::1]:8080/cb")).toBeNull();
  });
  it("refuses plain http elsewhere and things that aren't addresses", () => {
    expect(validateTidalRedirect("http://music.example.com/cb")).toMatch(/https/);
    expect(validateTidalRedirect("music.example.com")).toMatch(/full address/);
  });
});
