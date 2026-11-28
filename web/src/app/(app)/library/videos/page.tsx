"use client";

import { RequirePermission } from "@/components/settings/settings-nav";
import { VideosReview } from "@/components/videos/videos-review";

export default function Page() {
  return (
    <RequirePermission permission="metadata.edit">
      <VideosReview />
    </RequirePermission>
  );
}
