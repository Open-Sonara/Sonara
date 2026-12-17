import type { Metadata } from "next";
import { GuestPage } from "@/components/blend/guests/page/guest-page";

/**
 * Sonara Blend (Phase 42): `/blend-guest#<token>`, for people without an account. Outside `(app)` on purpose: no shell, no
 * player, no sign-in. `components/layout/providers.tsx` and `public/sw.js` leave this address alone too. The token stays in
 * the browser: what is behind `#` isn't sent, and the page takes it out of the address (`lib/blend/guest-session.ts`).
 */
export const metadata: Metadata = {
  title: "Blend for guests",
  description: "Take part in a Blend without an account.",
  robots: { index: false, follow: false, nocache: true },
  referrer: "no-referrer",
};

export default function Page() {
  return <GuestPage />;
}
