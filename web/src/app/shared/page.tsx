import type { Metadata } from "next";
import { SharedLinkView } from "@/components/insights/public/shared-link-view";

/**
 * Sonara Insights (Phase 43): `/shared#<token>`, what somebody shares with people without an account. Outside `(app)` on
 * purpose: no shell, no player, no sign-in. `components/layout/providers.tsx` and `public/sw.js` leave this address alone
 * too. The token stays in the browser: what is behind `#` isn't sent, and the page takes it out of the address
 * (`lib/insights/w5/public-link.ts`).
 */
export const metadata: Metadata = {
  title: "Shared statistics",
  description: "Statistics somebody shares with you.",
  robots: { index: false, follow: false, nocache: true },
  referrer: "no-referrer",
};

export default function Page() {
  return <SharedLinkView />;
}
