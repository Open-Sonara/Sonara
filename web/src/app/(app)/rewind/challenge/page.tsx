"use client";

import { ChallengeHub } from "@/components/rewind/challenge";
import { RequirePermission } from "@/components/settings/settings-nav";

export default function Page() {
  return (
    <RequirePermission permission="library.stream">
      <ChallengeHub />
    </RequirePermission>
  );
}
