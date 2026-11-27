"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Laptop, Smartphone } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { SettingsSection } from "@/components/settings/settings-section";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { ErrorState, ListSkeleton } from "@/components/ui/states";
import { authApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { UserSession } from "@/lib/api/types";
import { useAuth } from "@/lib/auth/auth-provider";
import { describeUserAgent, formatDateTime, formatRelativeTime } from "@/lib/utils/format";

export default function SessionsSettingsPage() {
  const queryClient = useQueryClient();
  const { signOut } = useAuth();
  const sessions = useQuery({ queryKey: queryKeys.sessions, queryFn: authApi.sessions });
  const [revoking, setRevoking] = useState<UserSession | null>(null);

  const revoke = async (session: UserSession) => {
    try {
      await authApi.revokeSession(session.id);
      toast.success("Session signed out");
      void queryClient.invalidateQueries({ queryKey: queryKeys.sessions });
    } catch (error) {
      toast.error(errorMessage(error, "Couldn’t sign out that session."));
      throw error;
    }
  };

  const items = sessions.data
    ? [...sessions.data.items].sort((a, b) => Number(b.current) - Number(a.current) || b.last_seen_at.localeCompare(a.last_seen_at))
    : [];

  return (
    <SettingsSection title="Sessions" description="Devices and browsers signed in to your account. Sign out any you don’t recognise.">
      {sessions.isPending ? (
        <ListSkeleton rows={3} />
      ) : sessions.isError ? (
        <ErrorState error={sessions.error} title="Couldn’t load your sessions" onRetry={() => void sessions.refetch()} />
      ) : (
        <ul className="grid gap-2">
          {items.map((session) => {
            const ua = session.user_agent ?? "";
            const Icon = /Mobile|Android|iPhone/.test(ua) ? Smartphone : Laptop;
            return (
              <li key={session.id} className="flex flex-wrap items-center gap-3 rounded-xl border bg-background/40 p-3">
                <Icon className="size-5 shrink-0 text-muted-foreground" aria-hidden />
                <div className="grid min-w-0 flex-1 gap-0.5">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="text-sm font-medium">{describeUserAgent(session.user_agent)}</span>
                    {session.current && <Badge>This device</Badge>}
                  </div>
                  <span className="text-xs text-muted-foreground">
                    {session.ip_address ?? "Unknown address"} · last active {formatRelativeTime(session.last_seen_at)} · signed in{" "}
                    {formatDateTime(session.created_at)}
                  </span>
                </div>
                {session.current ? (
                  <Button variant="outline" size="sm" onClick={() => void signOut()}>
                    Sign out
                  </Button>
                ) : (
                  <Button variant="outline" size="sm" onClick={() => setRevoking(session)}>
                    Revoke
                  </Button>
                )}
              </li>
            );
          })}
        </ul>
      )}
      <ConfirmDialog
        open={Boolean(revoking)}
        onOpenChange={(open) => !open && setRevoking(null)}
        title="Sign out this session?"
        description={`${describeUserAgent(revoking?.user_agent)} will need to sign in again.`}
        confirmLabel="Revoke session"
        destructive
        onConfirm={() => (revoking ? revoke(revoking) : undefined)}
      />
    </SettingsSection>
  );
}
