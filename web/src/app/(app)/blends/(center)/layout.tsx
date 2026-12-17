"use client";

import type { ReactNode } from "react";
import { BlendCenterShell } from "@/components/blend/center-shell";

/** Sonara Blend (Phase 42): the Blend center's frame (one Blend has its own: `../[id]/layout.tsx`). */
export default function BlendsLayout({ children }: { children: ReactNode }) {
  return <BlendCenterShell>{children}</BlendCenterShell>;
}
