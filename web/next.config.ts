import type { NextConfig } from "next";
import { PHASE_DEVELOPMENT_SERVER } from "next/constants";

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
      return [{ source: "/settings", destination: "/settings/profile", permanent: false }];
    },
    async rewrites() {
      if (!isDevServer) return [];
      return [{ source: "/api/:path*", destination: `${apiUrl}/api/:path*` }];
    },
  };
}
