// @vitest-environment node
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import { contentSecurityPolicy, isMediaSource, mediaSources } from "@/lib/security/csp";

/** The gateway's fallback copy of the policy, with its SONARA_CSP_MEDIA_ORIGINS placeholder. */
function gatewayPolicy(): string {
  const caddyfile = readFileSync(join(process.cwd(), "..", "deploy", "gateway", "Caddyfile"), "utf8");
  const match = caddyfile.match(/\?Content-Security-Policy "([^"]+)"/);
  if (!match) throw new Error("The Caddyfile has no default Content-Security-Policy");
  return match[1];
}

function directives(policy: string): Record<string, string[]> {
  return Object.fromEntries(
    policy
      .split(";")
      .map((d) => d.trim().split(/\s+/))
      .filter((parts) => parts[0])
      .map(([name, ...sources]) => [name, sources]),
  );
}

describe("content security policy", () => {
  it("matches the gateway's copy, whose media-src ends with SONARA_CSP_MEDIA_ORIGINS", () => {
    const gateway = directives(gatewayPolicy());
    expect(gateway["media-src"].at(-1)).toBe("{$SONARA_CSP_MEDIA_ORIGINS}");
    gateway["media-src"] = gateway["media-src"].slice(0, -1);
    expect(directives(contentSecurityPolicy())).toEqual(gateway);
  });

  it("adds storage origins to media-src only, once each", () => {
    const policy = directives(contentSecurityPolicy(["https://bucket.s3.eu-west-1.amazonaws.com", "http://192.168.1.5:9000", "https://bucket.s3.eu-west-1.amazonaws.com"]));
    expect(policy["media-src"].slice(-2)).toEqual(["https://bucket.s3.eu-west-1.amazonaws.com", "http://192.168.1.5:9000"]);
    expect(policy["img-src"]).not.toContain("http://192.168.1.5:9000");
    expect(policy["connect-src"]).toEqual(["'self'"]);
  });

  it("never lets an origin end the directive or add a keyword", () => {
    const policy = contentSecurityPolicy(["https://a.example.com; script-src *", "'unsafe-eval'", "*", "https:", "https://ok.example.com"]);
    expect(directives(policy)["script-src"]).toEqual(["'self'", "'unsafe-inline'"]);
    expect(directives(policy)["media-src"].at(-1)).toBe("https://ok.example.com");
    expect(policy).not.toContain("unsafe-eval");
  });

  it("accepts addresses with ports, wildcard hosts and IPv6", () => {
    for (const ok of ["https://x.r2.cloudflarestorage.com", "http://minio.lan:9000", "https://*.blob.core.windows.net", "http://[fd00::5]:9000"]) {
      expect(isMediaSource(ok)).toBe(true);
    }
    for (const bad of ["", "x.example.com", "ftp://x.example.com", "https://x.example.com/path", "https://x.example.com;", "'self'", "data:"]) {
      expect(isMediaSource(bad)).toBe(false);
    }
  });

  it("reads SONARA_CSP_MEDIA_ORIGINS separated by spaces or commas", () => {
    expect(mediaSources(" https://a.example.com,https://b.example.com  http://c.lan:9000 junk ")).toEqual(["https://a.example.com", "https://b.example.com", "http://c.lan:9000"]);
    expect(mediaSources(undefined)).toEqual([]);
  });
});
