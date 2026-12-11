import { readFileSync } from "node:fs";
import { join } from "node:path";
import type { NextConfig } from "next";
import { PHASE_DEVELOPMENT_SERVER } from "next/constants";

/** The web client version, reported when this browser registers as a Connect device. */
function webVersion(): string {
  try {
    return (JSON.parse(readFileSync(join(process.cwd(), "package.json"), "utf8")) as { version?: string }).version ?? "0.0.0";
  } catch {
    return process.env.npm_package_version ?? "0.0.0";
  }
}

/**
 * In development the browser talks to the Next.js dev server only; `/api/*`
 * is proxied to the FastAPI server so cookies behave as they do behind the
 * production gateway (Caddy routes `/api/*` itself, so no rewrites there).
 */
export default function config(phase: string): NextConfig {
  const isDevServer = phase === PHASE_DEVELOPMENT_SERVER;
  const apiUrl = (process.env.SONARA_API_URL ?? "http://localhost:8000").replace(/\/+$/, "");

  return {
    output: "standalone",
    poweredByHeader: false,
    env: {
      NEXT_PUBLIC_SONARA_WEB_VERSION: webVersion(),
      // Changes with every build; the service worker imports it so browsers pick up new builds.
      NEXT_PUBLIC_SONARA_BUILD: process.env.SONARA_BUILD_ID || `${webVersion()}-${Date.now().toString(36)}`,
    },
    reactStrictMode: true,
    turbopack: {
      rules: {
        "*.css": {
          loaders: ["@tailwindcss/turbopack"],
          as: "*.css",
        },
      },
    },
    async redirects() {
      return [
        { source: "/settings", destination: "/settings/profile", permanent: false },
        // Rewind replaced Wrapped (Phase 13): old links land on the matching Rewind.
        { source: "/wrapped", destination: "/rewind", permanent: false },
        { source: "/wrapped/:year(\\d{4})", destination: "/rewind/:year", permanent: false },
        { source: "/wrapped/:year(\\d{4})/:month(0[1-9]|1[0-2])", destination: "/rewind/:year-:month", permanent: false },
        { source: "/wrapped/:year(\\d{4})/:month([1-9])", destination: "/rewind/:year-0:month", permanent: false },
        { source: "/wrapped/:path*", destination: "/rewind", permanent: false },
      ];
    },
    async rewrites() {
      if (!isDevServer) return [];
      return [
        { source: "/api/:path*", destination: `${apiUrl}/api/:path*` },
        // Subsonic apps (Phase 39): the OpenSubsonic API, routed to the server by the gateway in production
        { source: "/rest/:path*", destination: `${apiUrl}/rest/:path*` },
      ];
    },
  };
}
