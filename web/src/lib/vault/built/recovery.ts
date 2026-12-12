/**
 * Sonara Vault (Phase 40): which recovery sections (W2) work on this build. The Vault shell's navigation
 * (`lib/vault/nav.ts`, W1) lists a section only when its flag is true, so nothing unbuilt is ever shown.
 * Not desktop-synced; no `next/*` imports.
 */
export const BUILT = {
  explorer: true,
  recycleBin: true,
  revisions: true,
  restores: true,
  restoreTests: true,
  recoveryMode: true,
} as const;
