/**
 * Sonara Vault (Phase 40) for Sonara Flow's editor: what the `vault_policy`, `vault_destination` and
 * `vault_recovery_point` pickers list (`GET /vault/choices/{type}`, `vault.manage`; the newest 200 complete recovery
 * points). Without vault.manage the server answers 403 and the picker says it couldn't load.
 * Not desktop-synced; no `next/*` imports.
 */
import { api } from "@/lib/api/client";
import type { UUID } from "@/lib/api/types";
import { vaultKeys } from "./realtime";

export type VaultChoiceType = "policy" | "destination" | "recovery_point";

/** One entry of a picker list: `hint` says "off", the destination kind, or the point's kind. */
export interface VaultChoice {
  id: UUID;
  name: string;
  hint: string | null;
}

export const vaultPickerApi = {
  choices: (type: VaultChoiceType) => api.get<{ items: VaultChoice[] }>(`/vault/choices/${type}`),
};

export const vaultPickerKeys = {
  choices: (type: VaultChoiceType) => [...vaultKeys.all, "choices", type] as const,
};

/** The picker field type → the list it reads. */
export const VAULT_PICKER_TYPES = {
  vault_policy: "policy",
  vault_destination: "destination",
  vault_recovery_point: "recovery_point",
} as const satisfies Record<string, VaultChoiceType>;
