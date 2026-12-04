"use client";

import { KeyRound } from "lucide-react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import type { ReactNode } from "react";
import { PageHeader } from "@/components/layout/page-header";
import { EmptyState } from "@/components/ui/states";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { canUseCollections } from "@/lib/collections/labels";
import { activeCollectionSection, COLLECTION_SECTIONS } from "@/lib/collections/nav";
import { cn } from "@/lib/utils";

function CollectionsNav() {
  const pathname = usePathname();
  const user = useCurrentUser();
  const sections = COLLECTION_SECTIONS.filter((s) => !s.permission || hasPermission(user, s.permission));
  const active = activeCollectionSection(pathname, sections);
  return (
    <nav aria-label="Collections" className="-mx-1 overflow-x-auto">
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

/** Shown instead of a Collections page to people without `collections.use`. */
export function CollectionsAccessNeeded() {
  return (
    <EmptyState
      icon={KeyRound}
      title="Collections isn’t available for your account"
      description="Collections need the “Use collections” permission (collections.use). Ask an administrator to add it to your role."
      className="mt-6"
    />
  );
}

/** The frame of the Collections pages (the section layout): title, section links, and the permission check. */
export function CollectionsShell({ children }: { children: ReactNode }) {
  const user = useCurrentUser();
  if (!canUseCollections(user)) return <CollectionsAccessNeeded />;
  return (
    <div className="grid min-w-0 gap-4 pt-4" data-testid="collections-shell">
      <PageHeader
        title="Collections"
        description="Albums, discographies and sets of recordings you want complete. Collections never move or delete your music."
        className="pb-0"
      />
      <CollectionsNav />
      <div className="min-w-0">{children}</div>
    </div>
  );
}
