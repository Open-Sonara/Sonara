/**
 * Sonara Vault (Phase 40): the Vault center's sections (§55.36), grouped, and who builds each. A section is listed
 * only once its page works: W1 turns its pages on in `built/ops.ts`, W2 in `built/recovery.ts` (never this file), so
 * nothing unbuilt is ever shown.
 *
 *   Backups      Overview            /vault               vault.manage   W1
 *                Recovery points     /vault/points        vault.restore  W1  (detail /vault/points/[id])
 *                Policies            /vault/policies      vault.manage   W1  (editor /vault/policies/[id], new: /vault/policies/new)
 *                Destinations        /vault/destinations  vault.manage   W1
 *                Scheduled backups   /vault/schedule      vault.manage   W1
 *                Active jobs         /vault/jobs          vault.use      W1  (everyone's with vault.manage, else your own)
 *   Recovery     Explorer            /vault/explorer      vault.restore  W2
 *                Recycle bin         /vault/recycle-bin   vault.use      W2
 *                Revision history    /vault/revisions     vault.use      W2
 *                Restore center      /vault/restores      vault.use      W2  (detail /vault/restores/[id])
 *                Restore tests       /vault/restore-tests vault.manage   W2
 *                Recovery mode       /vault/recovery-mode vault.manage   W2
 *   Health       Protection health   /vault/health        vault.manage   W1
 *                Protected operations /vault/operations   vault.use      W1  (everyone's with vault.restore or vault.manage)
 *                Storage usage       /vault/usage         vault.manage   W1
 *                Reports             /vault/reports       vault.manage   W1
 *   Settings     Settings            /vault/settings      vault.use      W1  (notifications for everyone; the rest vault.manage)
 *
 * Not desktop-synced; no `next/*` imports.
 */
import type { Permission, User } from "@/lib/api/types";
import { hasPermission } from "@/lib/auth/permissions";
import { BUILT as OPS } from "./built/ops";
import { BUILT as RECOVERY } from "./built/recovery";

export type VaultPageKey = keyof typeof OPS | keyof typeof RECOVERY;
export type VaultGroup = "backups" | "recovery" | "health" | "settings";

export interface VaultSection {
  key: VaultPageKey;
  href: string;
  label: string;
  group: VaultGroup;
  owner: "W1" | "W2";
  /** Shown only to people with this permission (`vault.use` is checked for the whole center). */
  permission: Permission;
}

export const VAULT_GROUP_LABELS: Record<VaultGroup, string> = {
  backups: "Backups",
  recovery: "Recovery",
  health: "Health and reports",
  settings: "Settings",
};

export const VAULT_SECTIONS: readonly VaultSection[] = [
  { key: "overview", href: "/vault", label: "Overview", group: "backups", owner: "W1", permission: "vault.manage" },
  { key: "points", href: "/vault/points", label: "Recovery points", group: "backups", owner: "W1", permission: "vault.restore" },
  { key: "policies", href: "/vault/policies", label: "Policies", group: "backups", owner: "W1", permission: "vault.manage" },
  { key: "destinations", href: "/vault/destinations", label: "Destinations", group: "backups", owner: "W1", permission: "vault.manage" },
  { key: "schedule", href: "/vault/schedule", label: "Scheduled backups", group: "backups", owner: "W1", permission: "vault.manage" },
  { key: "jobs", href: "/vault/jobs", label: "Active jobs", group: "backups", owner: "W1", permission: "vault.use" },
  { key: "explorer", href: "/vault/explorer", label: "Explorer", group: "recovery", owner: "W2", permission: "vault.restore" },
  { key: "recycleBin", href: "/vault/recycle-bin", label: "Recycle bin", group: "recovery", owner: "W2", permission: "vault.use" },
  { key: "revisions", href: "/vault/revisions", label: "Revision history", group: "recovery", owner: "W2", permission: "vault.use" },
  { key: "restores", href: "/vault/restores", label: "Restore center", group: "recovery", owner: "W2", permission: "vault.use" },
  { key: "restoreTests", href: "/vault/restore-tests", label: "Restore tests", group: "recovery", owner: "W2", permission: "vault.manage" },
  { key: "recoveryMode", href: "/vault/recovery-mode", label: "Recovery mode", group: "recovery", owner: "W2", permission: "vault.manage" },
  { key: "health", href: "/vault/health", label: "Protection health", group: "health", owner: "W1", permission: "vault.manage" },
  { key: "operations", href: "/vault/operations", label: "Protected operations", group: "health", owner: "W1", permission: "vault.use" },
  { key: "usage", href: "/vault/usage", label: "Storage usage", group: "health", owner: "W1", permission: "vault.manage" },
  { key: "reports", href: "/vault/reports", label: "Reports", group: "health", owner: "W1", permission: "vault.manage" },
  { key: "settings", href: "/vault/settings", label: "Settings", group: "settings", owner: "W1", permission: "vault.use" },
];

/** The pages that work on this build (`built/ops.ts` and `built/recovery.ts`). */
export const BUILT_PAGES: ReadonlySet<VaultPageKey> = new Set(
  Object.entries({ ...OPS, ...RECOVERY })
    .filter(([, on]) => on)
    .map(([key]) => key as VaultPageKey),
);

/** Whether a page is built (for links into it from other pages, e.g. "Browse" → the Explorer). */
export function vaultPageBuilt(key: VaultPageKey, built: ReadonlySet<VaultPageKey> = BUILT_PAGES): boolean {
  return built.has(key);
}

/** Whether someone may open the Vault center at all (`vault.use`). */
export function canUseVault(user: Pick<User, "permissions"> | null | undefined): boolean {
  return hasPermission(user, "vault.use");
}

/** The sections to list for a person: built pages they may open, in the center's order. */
export function visibleVaultSections(user: Pick<User, "permissions"> | null | undefined, built: ReadonlySet<VaultPageKey> = BUILT_PAGES): VaultSection[] {
  if (!canUseVault(user)) return [];
  return VAULT_SECTIONS.filter((s) => built.has(s.key) && hasPermission(user, s.permission));
}

/** The visible sections by group, in order; empty groups left out. */
export function groupedVaultSections(sections: readonly VaultSection[]): { group: VaultGroup; label: string; sections: VaultSection[] }[] {
  return (Object.keys(VAULT_GROUP_LABELS) as VaultGroup[])
    .map((group) => ({ group, label: VAULT_GROUP_LABELS[group], sections: sections.filter((s) => s.group === group) }))
    .filter((g) => g.sections.length > 0);
}

/** Where `/vault` sends someone who can't see the overview: the first section they may open (null: none). */
export function vaultLanding(user: Pick<User, "permissions"> | null | undefined, built: ReadonlySet<VaultPageKey> = BUILT_PAGES): string | null {
  const sections = visibleVaultSections(user, built);
  if (sections.some((s) => s.key === "overview")) return "/vault";
  return sections[0]?.href ?? null;
}

/** Which section a path belongs to (the longest matching href; the overview is `/vault` exactly). */
export function activeVaultSection(pathname: string, sections: readonly VaultSection[]): string | null {
  const path = pathname.length > 1 ? pathname.replace(/\/+$/, "") : pathname;
  if (path === "/vault") return sections.some((s) => s.href === "/vault") ? "/vault" : null;
  const match = sections
    .filter((s) => s.href !== "/vault" && (path === s.href || path.startsWith(`${s.href}/`)))
    .sort((a, b) => b.href.length - a.href.length)[0];
  return match ? match.href : null;
}
