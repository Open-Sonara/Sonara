"use client";

import type { ReactNode } from "react";
import { QualityShell } from "@/components/quality/quality-shell";

/** Sonara Quality (Phase 36): the Quality center's frame and section links around every page under it. */
export default function QualityLayout({ children }: { children: ReactNode }) {
  return <QualityShell>{children}</QualityShell>;
}
