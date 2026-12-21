import { type ReactNode, Suspense } from "react";
import { VisualizerCenterShell } from "@/components/visualizer/center-shell";

/** Sonara Visualizer (Phase 44): the center's frame. Which preset was opened is in the address, known only in the browser. */
export default function VisualizerLayout({ children }: { children: ReactNode }) {
  return (
    <Suspense>
      <VisualizerCenterShell>{children}</VisualizerCenterShell>
    </Suspense>
  );
}
