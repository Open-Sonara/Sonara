"use client";

import type { ReactNode } from "react";
import { AppShell } from "@/components/layout/app-shell";
import { Gate } from "@/components/layout/gate";
import { AppShellSkeleton } from "@/components/layout/skeletons";

export default function AppLayout({ children }: { children: ReactNode }) {
  return (
    <Gate area="app" fallback={<AppShellSkeleton />}>
      <AppShell>{children}</AppShell>
    </Gate>
  );
}
