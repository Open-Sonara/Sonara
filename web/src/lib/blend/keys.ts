/**
 * Sonara Blend (Phase 42): the query keys. Everything about one Blend sits under `blendKeys.one(id)`, so leaving a Blend
 * or a reconnect refreshes all of it at once. Pages take the root for what they show (the `blend.*` events refresh these,
 * see `./realtime.ts`) and add their own parts behind it: `[...blendKeys.votes(id), "mine"]`.
 * Not desktop-synced; no `next/*` imports.
 */
export const blendKeys = {
  all: ["blends"] as const,
  list: ["blends", "list"] as const,
  options: ["blends", "options"] as const,
  preferences: ["blends", "preferences"] as const,
  /** Invitations to you. */
  invitations: ["blends", "invitations"] as const,
  /** Your own taste profile. */
  taste: ["blends", "taste"] as const,
  administration: ["blends", "administration"] as const,
  one: (id: string) => ["blends", "one", id] as const,
  detail: (id: string) => ["blends", "one", id, "detail"] as const,
  jobs: (id: string) => ["blends", "one", id, "jobs"] as const,
  /** The playlist as it stands. */
  tracks: (id: string) => ["blends", "one", id, "tracks"] as const,
  snapshots: (id: string) => ["blends", "one", id, "snapshots"] as const,
  members: (id: string) => ["blends", "one", id, "members"] as const,
  /** Who was invited to this Blend, and its guests. */
  invited: (id: string) => ["blends", "one", id, "invited"] as const,
  privacy: (id: string) => ["blends", "one", id, "privacy"] as const,
  compatibility: (id: string) => ["blends", "one", id, "compatibility"] as const,
  discoveries: (id: string) => ["blends", "one", id, "discoveries"] as const,
  /** Votes, suggestions, what stays out, notes. */
  votes: (id: string) => ["blends", "one", id, "votes"] as const,
  /** Statistics, influence, history, recaps and challenges. */
  history: (id: string) => ["blends", "one", id, "history"] as const,
  collections: (id: string) => ["blends", "one", id, "collections"] as const,
  notifications: (id: string) => ["blends", "one", id, "notifications"] as const,
};
