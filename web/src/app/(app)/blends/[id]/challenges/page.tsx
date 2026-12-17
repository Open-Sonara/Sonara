"use client";

import { useBlend } from "@/components/blend/blend-shell";
import { ChallengesPage } from "@/components/blend/challenges/challenges-page";

/** Sonara Blend (Phase 42): the Blend's challenges and games. */
export default function Page() {
  return <ChallengesPage blend={useBlend()} />;
}
