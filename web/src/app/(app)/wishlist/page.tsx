"use client";

import { WishlistPage } from "@/components/discovery/wishlist-page";
import { RequirePermission } from "@/components/settings/settings-nav";

export default function Page() {
  return (
    <RequirePermission permission="library.stream">
      <WishlistPage />
    </RequirePermission>
  );
}
