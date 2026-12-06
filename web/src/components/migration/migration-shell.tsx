"use client";

/**
 * Sonara Migration (Phase 38): the frame of the Migration center's pages (the section layout): title, section links and
 * the permission check. MX owns this file. Sections come from `lib/migration/nav.ts` and appear only once their page
 * works.
 */
import { KeyRound } from "lucide-react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import type { ReactNode } from "react";
import { PageHeader } from "@/components/layout/page-header";
import { EmptyState } from "@/components/ui/states";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { activeMigrationSection, canUseMigration, visibleMigrationSections } from "@/lib/migration/nav";
import { cn } from "@/lib/utils";

function MigrationNav() {
  const pathname = usePathname();
  const user = useCurrentUser();
  const sections = visibleMigrationSections(user);
  const active = activeMigrationSection(pathname, sections);
  if (sections.length === 0) return null;
  return (
    <nav aria-label="Migration center" className="-mx-1 overflow-x-auto">
      <ul className="flex gap-1 px-1">
        {sections.map((s) => {
          const on = s.href === active;
          return (
            <li key={s.href}>
              <Link
                href={s.href}
                aria-current={on ? "page" : undefined}
                className={cn(
                  "flex h-9 items-center rounded-lg px-3 text-sm font-medium whitespace-nowrap outline-none transition-colors focus-visible:ring-2 focus-visible:ring-ring",
                  on ? "bg-accent text-foreground" : "text-muted-foreground hover:bg-accent/60 hover:text-foreground",
                )}
              >
                {s.label}
              </Link>
            </li>
          );
        })}
      </ul>
    </nav>
  );
}

/** Shown instead of a Migration center page to people without `migration.use`. */
export function MigrationAccessNeeded() {
  return (
    <EmptyState
      icon={KeyRound}
      title="The Migration center isn’t available for your account"
      description="The Migration center needs the migration.use permission. Ask an administrator to add it to your role."
      className="mt-6"
    />
  );
}

export function MigrationShell({ children }: { children: ReactNode }) {
  const user = useCurrentUser();
  if (!canUseMigration(user)) return <MigrationAccessNeeded />;
  return (
    <div className="grid min-w-0 gap-4 pt-4" data-testid="migration-shell">
      <PageHeader
        title="Migration center"
        description="Bring playlists, likes, ratings, listening history and more from other music apps and servers. You see a preview before anything is imported, and the source is never changed."
        className="pb-0"
      />
      <MigrationNav />
      <div className="min-w-0">{children}</div>
    </div>
  );
}
