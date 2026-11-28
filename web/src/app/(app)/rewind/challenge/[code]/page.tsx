"use client";

import { useParams } from "next/navigation";
import { ChallengeView } from "@/components/rewind/challenge";
import { RequirePermission } from "@/components/settings/settings-nav";

export default function Page() {
  const { code } = useParams<{ code: string }>();
  const value = decodeURIComponent(code);
  return (
    <RequirePermission permission="library.stream">
      <ChallengeView key={value} code={value} />
    </RequirePermission>
  );
}
