import { NextResponse, type NextRequest } from "next/server";
import { SESSION_COOKIE, pagePolicy } from "@/lib/security/page-csp";

/**
 * Sends the pages' Content Security Policy, with the storage addresses direct streaming uses added to `media-src`
 * (lib/security/page-csp.ts). Only in production: the development server needs a looser policy for its tooling, and
 * runs without one as before. Responses this doesn't touch get the gateway's copy of the policy.
 */
export async function proxy(request: NextRequest) {
  const response = NextResponse.next();
  if (process.env.NODE_ENV !== "production") return response;
  const policy = await pagePolicy({ headers: request.headers, session: request.cookies.get(SESSION_COOKIE)?.value, env: process.env });
  if (policy) response.headers.set("Content-Security-Policy", policy);
  return response;
}

export const config = {
  matcher: [
    {
      // Pages only: not the API (the gateway sends it to the API server anyway), built assets or the service worker.
      source: "/((?!api/|_next/static|_next/image|sw\\.js|sw-lib\\.js|sw-version\\.js|icon\\.svg|icons/|manifest\\.webmanifest|healthz).*)",
      missing: [
        { type: "header", key: "next-router-prefetch" },
        { type: "header", key: "purpose", value: "prefetch" },
      ],
    },
  ],
};
