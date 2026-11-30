/**
 * The pages' Content Security Policy. The web server sends it with every page (src/proxy.ts), adding to `media-src`
 * the storage addresses direct streaming sends the player to, so a location set to direct streaming in Settings →
 * Storage works without touching the environment. The gateway (deploy/gateway/Caddyfile) sends the same policy for
 * responses that don't carry one; `csp.test.ts` keeps the two equal.
 *
 * Next.js inlines bootstrap scripts, hence 'unsafe-inline' for scripts (no third-party script origins). YouTube's
 * privacy-enhanced player may be framed for music videos; Deezer and Apple previews and artwork load from their CDNs.
 */
const DIRECTIVES: readonly (readonly [string, readonly string[]])[] = [
  ["default-src", ["'self'"]],
  ["script-src", ["'self'", "'unsafe-inline'"]],
  ["style-src", ["'self'", "'unsafe-inline'"]],
  [
    "img-src",
    [
      "'self'",
      "data:",
      "blob:",
      "https://i.ytimg.com",
      "https://*.dzcdn.net",
      "https://*.mzstatic.com",
      "https://lastfm.freetls.fastly.net",
      "https://usercontent.jamendo.com",
      "https://archive.org",
      "https://*.archive.org",
      "https://resources.tidal.com",
      "https://*.sndcdn.com",
    ],
  ],
  ["media-src", ["'self'", "blob:", "https://*.dzcdn.net", "https://*.itunes.apple.com", "https://*.mzstatic.com", "https://*.jamendo.com", "https://archive.org", "https://*.archive.org"]],
  ["connect-src", ["'self'"]],
  ["font-src", ["'self'", "data:"]],
  ["worker-src", ["'self'", "blob:"]],
  ["manifest-src", ["'self'"]],
  ["frame-src", ["'self'", "https://www.youtube-nocookie.com", "https://player.vimeo.com", "https://www.dailymotion.com"]],
  ["frame-ancestors", ["'none'"]],
  ["base-uri", ["'self'"]],
  ["form-action", ["'self'"]],
  ["object-src", ["'none'"]],
];

/**
 * A source expression that is safe to put in the header: an origin such as `https://bucket.s3.amazonaws.com` or
 * `http://192.168.1.5:9000`, optionally with a `*.` wildcard host. Anything with spaces, `;`, `,` or quotes (which
 * would end the directive or the header) is refused, and so are keywords: only addresses are added.
 */
export function isMediaSource(value: string): boolean {
  return /^https?:\/\/(\*\.)?[A-Za-z0-9.-]+(:\d{1,5})?$|^https?:\/\/\[[0-9A-Fa-f:.]+\](:\d{1,5})?$/.test(value);
}

/** Space- or comma-separated addresses (`SONARA_CSP_MEDIA_ORIGINS`), keeping only the safe ones. */
export function mediaSources(value: string | null | undefined): string[] {
  return (value ?? "").split(/[\s,]+/).filter(isMediaSource);
}

/** The policy, with `mediaOrigins` added to `media-src` (unsafe or repeated ones are left out). */
export function contentSecurityPolicy(mediaOrigins: readonly string[] = []): string {
  return DIRECTIVES.map(([name, sources]) => {
    const all = name === "media-src" ? [...sources, ...mediaOrigins.filter(isMediaSource)] : sources;
    return `${name} ${Array.from(new Set(all)).join(" ")}`;
  }).join("; ");
}
