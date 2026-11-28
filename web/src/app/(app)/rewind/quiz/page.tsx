"use client";

import { useSearchParams } from "next/navigation";
import { Suspense } from "react";
import { QuizStart } from "@/components/rewind/quiz";
import { RequirePermission } from "@/components/settings/settings-nav";
import { parsePeriodKey } from "@/lib/rewind/rewind";

function Start() {
  const period = useSearchParams().get("period");
  return <QuizStart initialPeriod={period && parsePeriodKey(period) ? period : null} />;
}

export default function Page() {
  return (
    <RequirePermission permission="library.stream">
      <Suspense fallback={null}>
        <Start />
      </Suspense>
    </RequirePermission>
  );
}
