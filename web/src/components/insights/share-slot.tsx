"use client";

/**
 * Sonara Insights (Phase 43): where a dashboard, a report or an answer is shared from. W5 builds sharing: until the page
 * `shared` works there is nothing here, so nobody meets a button that does nothing.
 */
import Link from "next/link";
import { DropdownMenuItem } from "@/components/ui/dropdown-menu";
import { insightsPageBuilt } from "@/lib/insights/nav";

export function ShareItem({ kind, id }: { kind: "dashboard" | "report" | "run"; id: string }) {
  if (!insightsPageBuilt("shared")) return null;
  return (
    <DropdownMenuItem asChild>
      <Link href={`/insights/shared?${kind}=${id}`}>Share</Link>
    </DropdownMenuItem>
  );
}
