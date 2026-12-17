"use client";

import { useParams } from "next/navigation";
import { useBlend } from "@/components/blend/blend-shell";
import { ChallengePage } from "@/components/blend/challenges/challenge-page";

/** Sonara Blend (Phase 42): one challenge. */
export default function Page() {
  const { challengeId } = useParams<{ challengeId: string }>();
  return <ChallengePage blend={useBlend()} challengeId={challengeId} />;
}
