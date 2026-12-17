"use client";

import type { ReactNode } from "react";
import { useBlend } from "@/components/blend/blend-shell";
import { HistoryNav } from "@/components/blend/history/history-nav";

/** Sonara Blend (Phase 42): the parts of a Blend's history under its tab. */
export default function HistoryLayout({ children }: { children: ReactNode }) {
  const blend = useBlend();
  return (
    <div className="grid min-w-0 gap-6">
      <HistoryNav blendId={blend.id} />
      {children}
    </div>
  );
}
