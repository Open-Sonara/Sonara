"use client";

import { KeyRound } from "lucide-react";
import { MonitoredReleases } from "@/components/watch/center/monitored-releases";
import { EmptyState } from "@/components/ui/states";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";

export default function Page() {
  const user = useCurrentUser();
  if (!hasPermission(user, "collections.use")) {
    return (
      <EmptyState
        icon={KeyRound}
        title="Monitoring releases isn’t available for your account"
        description="Monitoring needs the Collections permission (collections.use). Ask an administrator to add it to your role. Release pages stay open to you."
        className="mt-2"
      />
    );
  }
  return <MonitoredReleases />;
}
