"use client";

/**
 * Sonara Blend (Phase 42), W3: the parts of a Blend's history (`/blends/[id]/history…`): how it changed, statistics,
 * influence, Blend Rewind and Time Machine, as a second row of links under the Blend's tabs.
 */
import { usePathname } from "next/navigation";
import { BlendLinks } from "@/components/blend/blend-parts";
import { activeBlendHref, blendHref } from "@/lib/blend/nav";

export const HISTORY_PAGES: readonly { path: string; label: string }[] = [
  { path: "/history", label: "How it changed" },
  { path: "/history/statistics", label: "Statistics" },
  { path: "/history/influence", label: "Influence" },
  { path: "/history/rewind", label: "Blend Rewind" },
  { path: "/history/time-machine", label: "Time Machine" },
];

export function HistoryNav({ blendId }: { blendId: string }) {
  const pathname = usePathname();
  const links = HISTORY_PAGES.map((p) => ({ href: blendHref(blendId, p.path), label: p.label }));
  return <BlendLinks label="History" links={links} active={activeBlendHref(pathname, links.map((l) => l.href), blendHref(blendId, "/history"))} />;
}
