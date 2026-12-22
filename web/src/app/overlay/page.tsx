import type { Metadata } from "next";
import { OverlayPage } from "@/components/visualizer/overlay/overlay-page";

/**
 * Sonara Visualizer (Phase 44): `/overlay#viz_…`, a page for streaming software (OBS, Streamlabs): see-through, what moves with
 * the music and what of the track its owner lets be shown, nothing else. Outside `(app)` on purpose: no account, no shell,
 * no player; `components/layout/providers.tsx` and `public/sw.js` leave this address alone. The secret is behind `#`: it
 * never reaches a server, and the page takes it out of the address (`lib/viz-app/overlay/token.ts`).
 */
export const metadata: Metadata = {
  title: "Overlay",
  description: "A Sonara overlay for streaming software.",
  robots: { index: false, follow: false, nocache: true },
  referrer: "no-referrer",
};

export default function Page() {
  return <OverlayPage />;
}
