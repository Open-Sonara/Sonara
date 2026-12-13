"use client";

import type { ReactNode } from "react";
import { TimeMachineShell } from "@/components/timemachine/time-machine-shell";

/** Sonara Time Machine (Phase 41): the Time Machine center's frame and section links around every page under it. */
export default function TimeMachineLayout({ children }: { children: ReactNode }) {
  return <TimeMachineShell>{children}</TimeMachineShell>;
}
