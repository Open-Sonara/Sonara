"use client";

/**
 * Sonara Time Machine (Phase 41), W2: the link from Rewind's pages to Historical Rewind (`/time-machine/rewind`), shown
 * once that page is built to people who may use Time Machine.
 */
import { Hourglass } from "lucide-react";
import Link from "next/link";
import { Button } from "@/components/ui/button";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { canUseTimeMachine, timeMachinePageBuilt } from "@/lib/timemachine/nav";

export function HistoricalRewindLink({ size = "default" }: { size?: "default" | "sm" }) {
  const user = useCurrentUser();
  if (!timeMachinePageBuilt("rewind") || !canUseTimeMachine(user)) return null;
  return (
    <Button variant="outline" size={size} asChild>
      <Link href="/time-machine/rewind" data-testid="rewind-historical-link">
        <Hourglass aria-hidden /> Rewind any period in Time Machine
      </Link>
    </Button>
  );
}
