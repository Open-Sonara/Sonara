/**
 * Module manifest types and an offline check. The server validates strictly; `POST /api/v1/modules/validate`
 * gives the full report.
 */

export const PERMISSIONS = [
  "library:read", "library:write", "playback:read", "playback:write", "playlists:read", "playlists:write",
  "statistics:read", "imports:create", "downloads:read", "downloads:request", "events:subscribe", "users:read",
] as const;

export const EVENTS = [
  "track.discovered", "track.imported", "track.identification_requested", "track.metadata_updated",
  "track.analysis_completed", "track.duplicate_detected", "playlist.created", "playlist.updated",
  "playlist.sync_completed", "playback.started", "playback.completed", "discovery.requested",
  "library.scan_requested", "library.scan_completed", "download.requested", "download.completed",
  "rewind.generated", "user.created", "system.started",
] as const;

export const CAPABILITIES = [
  "discovery_provider", "metadata_provider", "external_service", "music_video_provider", "recognition_provider",
  "acquisition_provider", "library_scanner", "filesystem_integration", "storage_integration",
  "notification_integration", "automation_integration", "ui_extension", "audio_analysis", "recommendation_engine",
  "export_provider", "theme",
] as const;

export type Permission = (typeof PERMISSIONS)[number];
export type EventType = (typeof EVENTS)[number];
export type Capability = (typeof CAPABILITIES)[number];

interface FrontendItem {
  id: string;
  title: string;
  description?: string;
  /** A Sonara permission the viewer needs (`library.view`, `system.manage`…). */
  permission?: string;
}

export interface Frontend {
  sidebar?: (FrontendItem & { icon?: string; source: string })[];
  settings_panels?: FrontendItem[];
  dashboard_cards?: (FrontendItem & { source: string; refresh_s?: number })[];
  context_actions?: (FrontendItem & {
    targets: ("track" | "album" | "artist" | "playlist")[];
    action: string;
    confirm?: string;
    destructive?: boolean;
  })[];
  page_actions?: (FrontendItem & { action: string; confirm?: string; destructive?: boolean })[];
  import_providers?: (FrontendItem & { action: string; input?: "url" | "text" | "none" })[];
  discovery_sections?: (FrontendItem & { source: string; refresh_s?: number })[];
  metadata_fields?: (FrontendItem & { entity: "track" | "album" | "artist"; type?: "text" | "number" | "url" | "date" })[];
  rewind_cards?: (FrontendItem & { source: string })[];
  right_panels?: (FrontendItem & { source: string })[];
  themes?: { id: string; name: string; mode?: "dark" | "light"; colors: Record<string, string> }[];
}

export interface ConfigField {
  type: "string" | "integer" | "number" | "boolean";
  title: string;
  description?: string;
  default?: unknown;
  enum?: (string | number)[];
  minimum?: number;
  maximum?: number;
  max_length?: number;
  pattern?: string;
  secret?: boolean;
  required?: boolean;
}

export interface Manifest {
  id: string;
  name: string;
  version: string;
  description?: string;
  author?: string;
  license?: string;
  homepage?: string;
  repository?: string;
  documentation?: string;
  sonara_api_version: "1";
  minimum_sonara_version?: string;
  maximum_sonara_version?: string;
  runtime: "container" | "remote";
  capabilities?: Capability[];
  permissions?: Permission[];
  events?: EventType[];
  network?: { required: boolean };
  entrypoint: string;
  hooks?: { timeout_ms?: number; retries?: number };
  config_schema?: Record<string, ConfigField>;
  provider?: {
    name?: string;
    capabilities: string[];
    url_patterns?: { kind: "track" | "album" | "artist" | "playlist"; pattern: string }[];
  };
  frontend?: Frontend;
}

const ID = /^[a-z0-9][a-z0-9-]*(\.[a-z0-9][a-z0-9-]*)+$/;
const SEMVER = /^\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?$/;

/** Problems Sonara would refuse (empty when it looks fine). */
export function checkManifest(manifest: Manifest): string[] {
  const problems: string[] = [];
  if (!ID.test(manifest.id)) problems.push("id: use a reverse-DNS style id such as community.example.scanner");
  if (!SEMVER.test(manifest.version)) problems.push("version: use 1.2.3");
  if (manifest.sonara_api_version !== "1") problems.push("sonara_api_version: this SDK speaks version 1");
  if (manifest.runtime !== "container" && manifest.runtime !== "remote") problems.push("runtime: container or remote");
  if (!/^https?:\/\/\S+$/.test(manifest.entrypoint)) problems.push("entrypoint: an http(s) address");
  for (const permission of manifest.permissions ?? [])
    if (!(PERMISSIONS as readonly string[]).includes(permission)) problems.push(`permissions: unknown ${permission}`);
  for (const event of manifest.events ?? [])
    if (!(EVENTS as readonly string[]).includes(event)) problems.push(`events: unknown ${event}`);
  for (const capability of manifest.capabilities ?? [])
    if (!(CAPABILITIES as readonly string[]).includes(capability)) problems.push(`capabilities: unknown ${capability}`);
  if (manifest.events?.length && !manifest.permissions?.includes("events:subscribe"))
    problems.push("events need the events:subscribe permission");
  return problems;
}
