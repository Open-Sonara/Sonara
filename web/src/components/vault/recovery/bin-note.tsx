"use client";

/**
 * Sonara Vault (Phase 40), W2: what delete dialogs say now that deleting is undoable. Playlists, folders, collections,
 * profiles, workflows, tags, genres and subscriptions go to the recycle bin (`recycle.capture`) for
 * `recycle_bin_days` (`GET /vault/recycle-bin/retention`), then they're deleted permanently. Demo guests' things
 * don't go to the bin, so they see no note. The note is a `<span>`: it fits inside a dialog's description paragraph.
 */
import { useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { plural } from "@/lib/vault/entities";
import { recycleApi, recycleKeys, type BinRetention } from "@/lib/vault/recycle";
import { cn } from "@/lib/utils";
import { useVaultAccess } from "./shared";

/** The recycle bin's retention, for people with `vault.use` (others don't read it; null while unknown). */
export function useBinRetention(): BinRetention | null {
  const access = useVaultAccess();
  const query = useQuery({ queryKey: recycleKeys.retention, queryFn: recycleApi.retention, enabled: access.use, staleTime: 5 * 60_000, retry: false });
  return access.use ? (query.data ?? null) : null;
}

export function RecycleBinNote({ className }: { className?: string }) {
  const access = useVaultAccess();
  const retention = useBinRetention();
  if (access.demo) return null;
  const days = retention ? plural(retention.days, "day") : null;
  const text = access.use
    ? days
      ? `It goes to the recycle bin: you can restore it there for ${days}, then it’s deleted permanently.`
      : "It goes to the recycle bin, where you can restore it until it’s deleted permanently."
    : "It goes to the recycle bin for a while, where an administrator can restore it.";
  return (
    <span className={cn("mt-2 block", className)} data-testid="vault-bin-note">
      {text}
      {access.use && (
        <>
          {" "}
          <Link href="/vault/recycle-bin" className="font-medium text-foreground underline underline-offset-4">
            Open the recycle bin
          </Link>
        </>
      )}
    </span>
  );
}
