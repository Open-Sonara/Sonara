"use client";

/**
 * Sonara Vault (Phase 40), W2: the job page's "Compare with backups" part. An import's `vault_comparison` names the
 * recovery point made before it (or the newest earlier one) and the newest one made after it finished; the Explorer
 * compares them (`/vault/explorer?from=&to=`). Shown to people with `vault.use` on runs that import.
 */
import Link from "next/link";
import { Button } from "@/components/ui/button";
import type { VaultComparison } from "@/lib/migration/types";
import { formatDateTime } from "@/lib/utils/format";
import type { JobPartProps, MigrationPart } from "./types";

function explorerPoint(id: string): string {
  return `/vault/explorer?point=${encodeURIComponent(id)}`;
}

function BeforeText({ comparison }: { comparison: VaultComparison }) {
  if (!comparison.from_point_id || !comparison.from_created_at) return null;
  return (
    <p>
      {comparison.from_migration_point
        ? `Sonara Vault made a recovery point for this import on ${formatDateTime(comparison.from_created_at)}, before anything was imported.`
        : `No recovery point was made for this import; the newest one before it started is from ${formatDateTime(comparison.from_created_at)}.`}
    </p>
  );
}

function VaultComparisonPart({ job }: JobPartProps) {
  const comparison = job.vault_comparison;
  if (!comparison) return null;
  const from = comparison.from_point_id;
  const to = comparison.to_point_id;
  return (
    <div className="grid gap-3 text-sm" data-testid="migration-vault-comparison">
      {comparison.state === "no_point_before" ? (
        <p className="text-muted-foreground">No recovery point from before this migration exists, so there is nothing to compare it with.</p>
      ) : (
        <>
          <BeforeText comparison={comparison} />
          {comparison.state === "ready" && to && comparison.to_created_at && <p>The newest recovery point since it finished is from {formatDateTime(comparison.to_created_at)}. Compare them to see what the migration added, removed and changed.</p>}
          {comparison.state === "running" && <p className="text-muted-foreground">Once the migration finishes and Sonara Vault makes a recovery point, you can compare the two here.</p>}
          {comparison.state === "needs_point" && <p className="text-muted-foreground">No recovery point was made since the migration finished. Once the next backup makes one, you can compare the two here.</p>}
          <div className="flex flex-wrap gap-2">
            {comparison.state === "ready" && from && to && (
              <Button asChild size="sm">
                <Link href={`/vault/explorer?from=${encodeURIComponent(from)}&to=${encodeURIComponent(to)}`}>Compare in the Explorer</Link>
              </Button>
            )}
            {from && (
              <Button asChild size="sm" variant="outline">
                <Link href={explorerPoint(from)}>Browse the point from before</Link>
              </Button>
            )}
          </div>
        </>
      )}
    </div>
  );
}

/** Job page: what Sonara Vault holds from before and after an import (`vault.use`). */
export const VaultComparisonView: MigrationPart<JobPartProps> = {
  available: true,
  owner: "MX",
  heading: "Compare with backups",
  permission: "vault.use",
  appliesTo: ({ job }) => job.vault_comparison !== null && job.vault_comparison !== undefined,
  Component: VaultComparisonPart,
};
