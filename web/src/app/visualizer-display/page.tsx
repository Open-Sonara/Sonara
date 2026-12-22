import type { Metadata } from "next";
import { DisplayPage } from "@/components/visualizer/display/display-page";

/**
 * Sonara Visualizer (Phase 44): `/visualizer-display`, the picture on another screen of the person (a television, a second
 * monitor, a tablet on the shelf). Outside `(app)` on purpose: no shell and no player, so it never plays a sound and never
 * becomes a device of Connect (`components/layout/providers.tsx` leaves the player out here). It needs a signed-in account.
 */
export const metadata: Metadata = {
  title: "Visualizer display",
  description: "The Visualizer on another screen.",
  robots: { index: false, follow: false, nocache: true },
  referrer: "no-referrer",
};

export default function Page() {
  return <DisplayPage />;
}
