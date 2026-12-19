"use client";

/**
 * Sonara Vault (Phase 40), W2: what deleting listening history, Watch data, Time Machine data (Phase 41) or an
 * account, or leaving a Blend (Phase 42), leaves in backups, in the dialogs that do it. The words are the server's
 * (`GET /vault/privacy`: which recovery points still hold the data and until when, and that restores apply the
 * deletion again). Someone else's account needs `vault.manage`;
 * without `vault.use`, for demo guests or when the answer fails, the dialog shows nothing extra. A `<span>`, so it
 * fits inside a dialog's description paragraph.
 */
import { useQuery } from "@tanstack/react-query";
import type { UUID } from "@/lib/api/types";
import { recycleApi, recycleKeys, type PrivacyExplanation } from "@/lib/vault/recycle";
import { cn } from "@/lib/utils";
import { useVaultAccess } from "./shared";

export type PrivacyKind = keyof Pick<PrivacyExplanation, "history_deletion" | "watch_deletion" | "account_deletion" | "timemachine_deletion" | "blend_deletion" | "selection_deletion" | "insights_deletion">;

export function PrivacyNote({ kind, userId, className }: { kind: PrivacyKind; /** Someone else's account (`vault.manage`). */ userId?: UUID | null; className?: string }) {
  const access = useVaultAccess();
  const other = userId ?? null;
  const allowed = other ? access.manage : access.use;
  const query = useQuery({ queryKey: recycleKeys.privacy(other), queryFn: () => recycleApi.privacy(other), enabled: allowed, staleTime: 60_000, retry: false });
  const text = allowed ? query.data?.[kind] : undefined;
  if (!text) return null;
  return (
    <span className={cn("mt-2 block", className)} data-testid="vault-privacy-note">
      {text}
    </span>
  );
}
