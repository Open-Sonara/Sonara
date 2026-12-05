"use client";

/**
 * Sonara Watch (Phase 37): the frame of the Watch pages (the section layout): title, section links and the
 * permission check. WX owns this file. Sections come from `lib/watch/nav.ts` and appear only once their page works.
 */
import { KeyRound } from "lucide-react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import type { ReactNode } from "react";
import { PageHeader } from "@/components/layout/page-header";
import { EmptyState } from "@/components/ui/states";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { cn } from "@/lib/utils";
import { activeWatchSection, canUseWatch, visibleWatchSections } from "@/lib/watch/nav";

function WatchNav() {
  const pathname = usePathname();
  const user = useCurrentUser();
  const sections = visibleWatchSections(user);
  const active = activeWatchSection(pathname, sections);
  if (sections.length === 0) return null;
  return (
    <nav aria-label="Watch" className="-mx-1 overflow-x-auto">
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

/** Shown instead of a Watch page to people without `library.stream`. */
export function WatchAccessNeeded() {
  return (
    <EmptyState
      icon={KeyRound}
      title="Watch isn’t available for your account"
      description="Watch needs the “Stream music” permission (library.stream). Ask an administrator to add it to your role."
      className="mt-6"
    />
  );
}

export function WatchShell({ children }: { children: ReactNode }) {
  const user = useCurrentUser();
  if (!canUseWatch(user)) return <WatchAccessNeeded />;
  return (
    <div className="grid min-w-0 gap-4 pt-4" data-testid="watch-shell">
      <PageHeader
        title="Watch"
        description="Artists you follow, releases on the way and new music found for you. Sonara never deletes or replaces music because of monitoring."
        className="pb-0"
      />
      <WatchNav />
      <div className="min-w-0">{children}</div>
    </div>
  );
}
