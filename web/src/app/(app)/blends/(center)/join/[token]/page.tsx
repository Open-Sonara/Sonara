"use client";

import { useParams } from "next/navigation";
import { JoinPage } from "@/components/blend/people/invitations-page";

/** Sonara Blend (Phase 42): a link to a Blend. Signed-out people sign in first and come back here. */
export default function Page() {
  const { token } = useParams<{ token: string }>();
  return <JoinPage token={decodeURIComponent(token)} />;
}
