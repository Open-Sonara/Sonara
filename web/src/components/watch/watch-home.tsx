"use client";

/**
 * Sonara Watch (Phase 37): the Watch center's landing page (`/watch`). WX replaces this with the Overview (§53.33's
 * metrics) and adds "overview" to `lib/watch/built/center.ts`. Until then it links the pages that work, or says
 * plainly that none do yet.
 */
import { ChevronRight, Radar } from "lucide-react";
import Link from "next/link";
import { EmptyState } from "@/components/ui/states";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { visibleWatchSections } from "@/lib/watch/nav";

export function WatchHome() {
  const user = useCurrentUser();
  const sections = visibleWatchSections(user).filter((s) => s.key !== "overview");
  if (sections.length === 0) {
    return (
      <EmptyState
        icon={Radar}
        title="No Watch pages are available yet"
        description="Following artists, upcoming releases, the release calendar, Release Radar and the Discovery Inbox come with Sonara Watch (Phase 37). They appear here as they become available on this server."
        className="mt-2"
      />
    );
  }
  return (
    <ul className="grid gap-2 sm:grid-cols-2" data-testid="watch-pages">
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
