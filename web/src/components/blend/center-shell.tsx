"use client";

/**
 * Sonara Blend (Phase 42): the frame of the center's pages (`/blends`, invitations, my taste, settings): title, links and
 * the permission check. The links come from `lib/blend/nav.ts` and appear only once their page works. One Blend has a
 * frame of its own (`./blend-shell.tsx`).
 */
import { usePathname } from "next/navigation";
import type { ReactNode } from "react";
import { PageHeader } from "@/components/layout/page-header";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { activeBlendHref, BLENDS_HOME, canUseBlends, visibleBlendSections } from "@/lib/blend/nav";
import { BlendLinks, BlendsAccessNeeded } from "./blend-parts";

export function BlendCenterShell({ children }: { children: ReactNode }) {
  const user = useCurrentUser();
  const pathname = usePathname();
  if (!canUseBlends(user)) return <BlendsAccessNeeded />;
  const sections = visibleBlendSections(user);
  return (
    <div className="grid min-w-0 gap-4 pt-4 md:pt-6" data-testid="blends-shell">
      <PageHeader title="Blends" description="Playlists made from the taste of several people, with what each of them chose to share." className="pb-0" />
      <BlendLinks label="Blends" links={sections} active={activeBlendHref(pathname, sections.map((s) => s.href), BLENDS_HOME)} />
      <div className="grid min-w-0 content-start gap-6">{children}</div>
    </div>
  );
}
