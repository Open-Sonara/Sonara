"use client";

import { useParams } from "next/navigation";
import { Suspense } from "react";
import { QuizRunner } from "@/components/rewind/quiz";
import { RequirePermission } from "@/components/settings/settings-nav";

export default function Page() {
  const { id } = useParams<{ id: string }>();
  return (
    <RequirePermission permission="library.stream">
      <Suspense fallback={null}>
        <QuizRunner key={id} quizId={id} />
      </Suspense>
    </RequirePermission>
  );
}
