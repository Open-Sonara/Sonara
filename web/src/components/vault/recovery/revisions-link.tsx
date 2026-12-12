"use client";

/**
 * Sonara Vault (Phase 40), W2: a "History" link from something people configure (a profile, a storage rule, a
 * module's or a theme's settings) to its revisions on the revision history page. Shown only with `vault.use`, never
 * to demo guests (Vault refuses them); the revisions themselves are filtered by the server to what you may see.
 */
import { History } from "lucide-react";
import Link from "next/link";
import { Button } from "@/components/ui/button";
import { revisionsHref } from "@/lib/vault/revisions";
import { useVaultAccess } from "./shared";

/** Whether revision history is open to you (`vault.use`, not a demo guest). */
export function useCanSeeRevisions(): boolean {
  return useVaultAccess().use;
}

export function RevisionsLink({
  entityType,
  entityId,
  what,
  label = "History",
  variant = "ghost",
  className,
}: {
  entityType: string;
  entityId: string;
  /** Says whose history it is to screen readers ("“Lossless”"); the visible text stays `label`. */
  what?: string;
  label?: string;
  variant?: "ghost" | "outline";
  className?: string;
}) {
  const allowed = useCanSeeRevisions();
  if (!allowed) return null;
  return (
    <Button asChild size="sm" variant={variant} className={className}>
      <Link href={revisionsHref(entityType, entityId)} data-testid="revisions-link">
        <History aria-hidden />
        {label}
        {what ? (
          <>
            {" "}
            <span className="sr-only">of {what}</span>
          </>
        ) : null}
      </Link>
    </Button>
  );
}
