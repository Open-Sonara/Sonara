"use client";

import type { ReactNode } from "react";
import { CollectionsShell } from "@/components/collections/collections-shell";

/** Sonara Collections (Phase 35): the Collections center's frame and section links around every page under it. */
export default function CollectionsLayout({ children }: { children: ReactNode }) {
  return <CollectionsShell>{children}</CollectionsShell>;
}
