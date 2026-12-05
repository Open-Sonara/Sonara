"use client";

/**
 * Sonara Quality (Phase 36): the Quality center's landing page (`/quality`). QX replaces this with the Overview
 * (§52.30's metrics) and adds "overview" to `lib/quality/built/experience.ts`. Until then it links the pages that
 * work, or says plainly that none do yet.
 */
import { AudioWaveform, ChevronRight } from "lucide-react";
import Link from "next/link";
import { EmptyState } from "@/components/ui/states";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { visibleSections } from "@/lib/quality/nav";

export function QualityHome() {
  const user = useCurrentUser();
  const sections = visibleSections(user).filter((s) => s.key !== "overview");
  if (sections.length === 0) {
    return (
      <EmptyState
        icon={AudioWaveform}
        title="No Quality pages are available yet"
        description="Audio analysis, quality profiles, upgrades and backups of replaced audio come with Sonara Quality (Phase 36). They appear here as they become available on this server."
        className="mt-2"
      />
    );
  }
  return (
    <ul className="grid gap-2 sm:grid-cols-2" data-testid="quality-pages">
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
