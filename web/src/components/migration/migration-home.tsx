"use client";

/**
 * Sonara Migration (Phase 38): the Migration center's landing page (`/migration`). MX replaces this with the Overview
 * (§54.41's dashboard) and adds "overview" to `lib/migration/built/center.ts`. Until then it links the pages that
 * work, or says plainly that none do yet.
 */
import { ArrowRightLeft, ChevronRight } from "lucide-react";
import Link from "next/link";
import { EmptyState } from "@/components/ui/states";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { visibleMigrationSections } from "@/lib/migration/nav";

export function MigrationHome() {
  const user = useCurrentUser();
  const sections = visibleMigrationSections(user).filter((s) => s.key !== "overview");
  if (sections.length === 0) {
    return (
      <EmptyState
        icon={ArrowRightLeft}
        title="No Migration center pages are available yet"
        description="Connecting sources, previewing and running migrations, the review queue, exports and rollback come with Sonara Migration (Phase 38). They appear here as they become available on this server."
        className="mt-2"
      />
    );
  }
  return (
    <ul className="grid gap-2 sm:grid-cols-2" data-testid="migration-pages">
      {sections.map((s) => (
        <li key={s.key}>
          <Link href={s.href} className="flex min-w-0 items-center gap-3 rounded-2xl border bg-card p-4 font-medium outline-none transition-colors hover:bg-accent/40 focus-visible:ring-2 focus-visible:ring-ring">
            <span className="min-w-0 flex-1">{s.label}</span>
            <ChevronRight className="size-4 text-muted-foreground" aria-hidden />
          </Link>
        </li>
      ))}
    </ul>
  );
}
