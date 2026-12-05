"use client";

import type { ReactNode } from "react";
import { WatchShell } from "@/components/watch/watch-shell";

/** Sonara Watch (Phase 37): the Watch center's frame and section links around every page under it. */
export default function WatchLayout({ children }: { children: ReactNode }) {
  return <WatchShell>{children}</WatchShell>;
}
