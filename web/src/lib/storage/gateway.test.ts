import { describe, expect, it } from "vitest";
import { buildGatewayBody, gatewayCheckVerdict, gatewayDirty, gatewayDraft, gatewayUrl, sonaraOriginIssue, validateGateway, workerSettings } from "./gateway";
import type { LocationGateway } from "./types";

const SECRET = "a".repeat(40);
const saved: LocationGateway = {
  url: "https://media.example.com",
  secret: { id: "c1", fingerprint: "sha256:12345678", set_at: "2026-12-01T10:00:00Z", last_used_at: null },
  previous_secret: null,
  max_streams_per_user: 2,
  worker: { location_id: "loc1", bucket: "my-music", key_prefix: "library/" },
};

describe("gateway settings", () => {
  it("accepts only an https address without credentials, query or fragment", () => {
    expect(gatewayUrl(" https://media.example.com/ ")).toBe("https://media.example.com");
    expect(gatewayUrl("https://gw.you.workers.dev/sonara")).toBe("https://gw.you.workers.dev/sonara");
    for (const bad of ["http://media.example.com", "https://u:p@media.example.com", "https://media.example.com/?a=1", "https://media.example.com/#x", "media.example.com", ""]) {
      expect(gatewayUrl(bad)).toBeNull();
    }
  });

  it("needs a secret for a first setup, of 32 to 512 characters without spaces", () => {
    expect(validateGateway({ url: "", secret: "", maxStreams: null }, { hasSecret: false })).toEqual({
      url: "Enter the Worker’s address.",
      secret: "Enter the secret you gave the Worker.",
    });
    expect(validateGateway({ url: "https://media.example.com", secret: "short", maxStreams: null }, { hasSecret: false }).secret).toMatch(/32 to 512/);
    expect(validateGateway({ url: "https://media.example.com", secret: `${"a".repeat(20)} ${"b".repeat(20)}`, maxStreams: null }, { hasSecret: false }).secret).toMatch(/without spaces/);
    expect(validateGateway({ url: "https://media.example.com", secret: "", maxStreams: null }, { hasSecret: true })).toEqual({});
    expect(validateGateway({ url: "https://media.example.com", secret: SECRET, maxStreams: 101 }, { hasSecret: false }).maxStreams).toMatch(/0 to 100/);
    expect(validateGateway({ url: "http://media.example.com", secret: SECRET, maxStreams: 3 }, { hasSecret: false }).url).toMatch(/https/);
  });

  it("sends the secret only when one was typed", () => {
    expect(buildGatewayBody({ url: "https://media.example.com/", secret: "", maxStreams: null })).toEqual({ url: "https://media.example.com", max_streams_per_user: 0 });
    expect(buildGatewayBody({ url: "https://media.example.com", secret: ` ${SECRET} `, maxStreams: 3 })).toEqual({ url: "https://media.example.com", secret: SECRET, max_streams_per_user: 3 });
  });

  it("knows when something changed", () => {
    const draft = gatewayDraft(saved);
    expect(draft).toEqual({ url: "https://media.example.com", secret: "", maxStreams: 2 });
    expect(gatewayDirty(draft, saved)).toBe(false);
    expect(gatewayDirty({ ...draft, url: "https://media.example.com/" }, saved)).toBe(false);
    expect(gatewayDirty({ ...draft, secret: SECRET }, saved)).toBe(true);
    expect(gatewayDirty({ ...draft, maxStreams: null }, saved)).toBe(true);
    expect(gatewayDirty(gatewayDraft(null), null)).toBe(false);
  });

  it("writes the Worker's settings, without any secret", () => {
    const text = workerSettings({ id: "loc1", bucket: "my-music", prefix: "library/" }, "https://music.example.com");
    expect(text).toContain('bucket_name = "my-music"');
    expect(text).toContain('SONARA_URL = "https://music.example.com"');
    expect(text).toContain('SONARA_LOCATION_ID = "loc1"');
    expect(text).toContain('KEY_PREFIX = "library/"');
    expect(text).not.toMatch(/SECRET/);
    expect(sonaraOriginIssue("https://music.example.com")).toBeNull();
    expect(sonaraOriginIssue("http://localhost:3000")).toMatch(/https/);
  });

  it("explains what the gateway check found", () => {
    expect(gatewayCheckVerdict("ok", "ok")).toEqual({ ok: true, text: "Playback through the gateway works in this browser." });
    expect(gatewayCheckVerdict("csp", null).text).toMatch(/Reload the page/);
    expect(gatewayCheckVerdict("error", null).text).toMatch(/GATEWAY_SECRET/);
    expect(gatewayCheckVerdict("ok", "error").text).toMatch(/ALLOWED_ORIGINS/);
    expect(gatewayCheckVerdict("timeout", null).ok).toBe(false);
  });
});
