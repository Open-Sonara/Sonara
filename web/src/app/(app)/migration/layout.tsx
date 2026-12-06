"use client";

import type { ReactNode } from "react";
import { MigrationShell } from "@/components/migration/migration-shell";

/** Sonara Migration (Phase 38): the Migration center's frame and section links around every page under it. */
export default function MigrationLayout({ children }: { children: ReactNode }) {
  return <MigrationShell>{children}</MigrationShell>;
}
