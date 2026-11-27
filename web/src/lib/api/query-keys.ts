import type { SettingsGroup } from "./types";

export const queryKeys = {
  me: ["auth", "me"] as const,
  setupStatus: ["setup", "status"] as const,
  setupSummary: ["setup", "summary"] as const,
  systemInfo: ["system", "info"] as const,
  systemStatus: ["system", "status"] as const,
  integrations: ["integrations"] as const,
  sessions: ["auth", "sessions"] as const,
  invite: (token: string) => ["auth", "invite", token] as const,
  users: (q: string) => ["users", "list", q] as const,
  usersAll: ["users"] as const,
  roles: ["roles"] as const,
  invites: ["invites"] as const,
  settings: ["settings"] as const,
  settingsGroup: (group: SettingsGroup) => ["settings", group] as const,
  libraryRoots: ["library", "roots"] as const,
  libraryBrowse: (path: string | null) => ["library", "browse", path ?? ""] as const,
  audit: (action: string) => ["audit", action] as const,
};
