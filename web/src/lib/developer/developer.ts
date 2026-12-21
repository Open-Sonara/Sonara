import type { ApiKey, WidgetOptions } from "@/lib/api/types";

/** API key scopes with one-line explanations (Sonara-Docs DEVELOPERS.md, "Authentication"). */
export const SCOPES: { value: string; label: string; description: string }[] = [
  { value: "playback:read", label: "Read playback", description: "Now Playing, recently played, devices, the queue and the event stream." },
  { value: "playback:write", label: "Control playback", description: "Control your devices and the queue." },
  { value: "library:read", label: "Read the library", description: "Tracks, albums, artists, search, artwork, lyrics, recommendations, favorites and ratings." },
  { value: "library:write", label: "Change the library", description: "Favorites, ratings and edits your account is allowed to make." },
  { value: "playlists:read", label: "Read playlists", description: "Your playlists, folders and smart playlists." },
  { value: "playlists:write", label: "Change playlists", description: "Create and edit playlists, folders and smart playlists." },
  { value: "statistics:read", label: "Read statistics", description: "Your statistics: Insights, Rewind, Time Machine and your listening history." },
  { value: "downloads:read", label: "Read downloads", description: "Acquisition jobs and their progress." },
  { value: "downloads:write", label: "Request downloads", description: "Request and manage acquisition jobs (your role’s permissions still apply)." },
  { value: "imports:write", label: "Start imports", description: "Playlist imports, synchronized sources and link imports." },
  { value: "library:scan", label: "Scan the library", description: "Start library scans and follow their progress (needs a role that may scan)." },
  { value: "inbox:write", label: "Upload to the Inbox", description: "Hand audio files to the Inbox, which sorts them into the library (needs a role that may upload)." },
  { value: "flow:run", label: "Run workflows", description: "Start your Sonara Flow workflows that have a manual trigger (POST /flow/workflows/{id}/run); needs the Use Flow permission." },
  { value: "visualizer:read", label: "Read the visualizer", description: "Visualizer presets, collections and palettes, and the levels and beats of what you play. Never the music itself." },
];

export function scopeLabel(scope: string): string {
  return SCOPES.find((s) => s.value === scope)?.label ?? scope;
}

export type KeyState = "active" | "expired" | "revoked";

export function keyState(key: Pick<ApiKey, "revoked_at" | "expires_at">, now: Date = new Date()): KeyState {
  if (key.revoked_at) return "revoked";
  if (key.expires_at && Date.parse(key.expires_at) <= now.getTime()) return "expired";
  return "active";
}

const HANDLE = /^[a-z0-9][a-z0-9_-]{2,31}$/;

/** Public handles: 3–32 of a-z, 0-9, “-” and “_”, starting with a letter or digit (unique on the server). */
export function handleProblem(handle: string): string | null {
  if (!handle) return null;
  if (handle.length < 3 || handle.length > 32) return "Use 3–32 characters.";
  if (!HANDLE.test(handle)) return "Use lower-case letters, digits, “-” and “_”, starting with a letter or digit.";
  return null;
}

/** What a handle shares, as full URLs (only what the owner turned on is answered; the rest is 404). */
export function publicUrls(origin: string, handle: string): { label: string; url: string }[] {
  const base = `${origin.replace(/\/+$/, "")}/api/v1/public/users/${encodeURIComponent(handle)}`;
  return [
    { label: "Now Playing (JSON)", url: `${base}/now-playing` },
    { label: "Now Playing (SVG image)", url: `${base}/now-playing.svg` },
    { label: "Recently played", url: `${base}/recently-played` },
    { label: "Statistics", url: `${base}/statistics` },
  ];
}

export interface WidgetCode {
  id: "iframe" | "obs" | "script" | "markdown" | "png" | "json";
  label: string;
  description: string;
  code: string;
}

/** A widget's frame size for its layout (the iframe and the script use the same). */
export function widgetSize(layout: WidgetOptions["layout"]): { width: number; height: number } {
  return layout === "compact" ? { width: 360, height: 88 } : { width: 480, height: 128 };
}

/** Embed codes for a widget. They contain only the widget's own public token, never a user name or key. */
export function widgetCodes(origin: string, token: string, layout: WidgetOptions["layout"] = "expanded"): WidgetCode[] {
  const base = `${origin.replace(/\/+$/, "")}/api/v1/public/widgets/${encodeURIComponent(token)}`;
  const { width, height } = widgetSize(layout);
  return [
    {
      id: "iframe",
      label: "Website (iframe)",
      description: "Refreshes itself. Only sites in the allowed domains can frame it, when you set some.",
      code: `<iframe src="${base}.html" width="${width}" height="${height}" style="border:0" title="Now playing" loading="lazy"></iframe>`,
    },
    { id: "obs", label: "OBS browser source", description: `Add a Browser source with this URL, ${width} × ${height}. Transparent backgrounds work.`, code: `${base}.html` },
    { id: "script", label: "Script tag", description: "Inserts the iframe where the tag is.", code: `<script src="${base}.js" data-width="${width}px" data-height="${height}px"></script>` },
    { id: "markdown", label: "Markdown image (SVG)", description: "For READMEs and profiles. Images can’t be limited to domains.", code: `![Now playing](${base}.svg)` },
    { id: "png", label: "PNG snapshot", description: "For places that don’t show SVG.", code: `${base}.png` },
    { id: "json", label: "JSON", description: "Now Playing data for your own code; CORS only for the allowed domains.", code: `${base}.json` },
  ];
}

const DOMAIN = /^(\*\.)?([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$|^localhost$/;

/** Allowed domains from a textarea (one per line or comma-separated), with the ones that aren't host names. */
export function parseDomains(text: string): { domains: string[]; invalid: string[] } {
  const items = text
    .split(/[\s,]+/)
    .map((d) => d.trim().toLowerCase().replace(/^https?:\/\//, "").replace(/\/.*$/, ""))
    .filter(Boolean);
  const unique = [...new Set(items)];
  return { domains: unique.filter((d) => DOMAIN.test(d)), invalid: unique.filter((d) => !DOMAIN.test(d)) };
}

/** "Private until 14:30" etc. for the private session line. */
export function privateUntilText(until: string | null, now: Date = new Date()): string | null {
  if (!until) return null;
  const at = new Date(until);
  if (Number.isNaN(at.getTime()) || at.getTime() <= now.getTime()) return null;
  const sameDay = at.toDateString() === now.toDateString();
  return `Private until ${at.toLocaleString(undefined, sameDay ? { timeStyle: "short" } : { dateStyle: "medium", timeStyle: "short" })}`;
}
