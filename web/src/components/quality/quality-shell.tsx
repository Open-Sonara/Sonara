"use client";

import { KeyRound } from "lucide-react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import type { ReactNode } from "react";
import { InsightsLink } from "@/components/insights/insights-link";
import { PageHeader } from "@/components/layout/page-header";
import { EmptyState } from "@/components/ui/states";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { activeQualitySection, canUseQuality, visibleSections } from "@/lib/quality/nav";
import { cn } from "@/lib/utils";

function QualityNav() {
  const pathname = usePathname();
  const user = useCurrentUser();
  const sections = visibleSections(user);
  const active = activeQualitySection(pathname, sections);
  if (sections.length === 0) return null;
  return (
    <nav aria-label="Quality" className="-mx-1 overflow-x-auto">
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

/** Shown instead of a Quality page to people without `quality.use`. */
export function QualityAccessNeeded() {
  return (
    <EmptyState
      icon={KeyRound}
      title="Quality isn’t available for your account"
      description="The Quality center needs the “Use quality” permission (quality.use). Ask an administrator to add it to your role."
      className="mt-6"
    />
  );
}

/** The frame of the Quality pages (the section layout): title, section links, and the permission check. */
export function QualityShell({ children }: { children: ReactNode }) {
  const user = useCurrentUser();
  if (!canUseQuality(user)) return <QualityAccessNeeded />;
  return (
    <div className="grid min-w-0 gap-4 pt-4" data-testid="quality-shell">
      <PageHeader
        title="Quality"
        description="How your audio is encoded, whether it’s intact, and better versions of it. Sonara never changes or deletes audio because of an analysis."
        actions={<InsightsLink page="quality" size="default" />}
        className="pb-0"
      />
      <QualityNav />
      <div className="min-w-0">{children}</div>
    </div>
  );
}
