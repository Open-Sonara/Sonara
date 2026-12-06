"use client";

import Link from "next/link";
import { useQuery } from "@tanstack/react-query";
import { AuthCard } from "@/components/auth/auth-card";
import { RegisterForm } from "@/components/auth/register-form";
import { CenteredCardSkeleton } from "@/components/layout/skeletons";
import { Button } from "@/components/ui/button";
import { ErrorState } from "@/components/ui/states";
import { authApi } from "@/lib/api/endpoints";
import { queryKeys } from "@/lib/api/query-keys";
import type { InviteClaim } from "@/lib/api/types";
import { roleLabel } from "@/lib/auth/permissions";
import { formatDateTime } from "@/lib/utils/format";

export const signInLink = (
  <>
    Already have an account?{" "}
    <Link href="/login" className="font-medium text-foreground underline-offset-4 hover:underline">
      Sign in
    </Link>
  </>
);

/** The name a claimed account goes by on the register page: its display name, else its username. */
export function claimName(claim: Pick<InviteClaim, "username" | "display_name">): string {
  return claim.display_name.trim() || claim.username;
}

/** Registering with an invitation (`/register?invite=…`). A claim invitation (Phase 38) says whose account it takes over. */
export function InviteRegistration({ token }: { token: string }) {
  const invite = useQuery({ queryKey: queryKeys.invite(token), queryFn: () => authApi.checkInvite(token), staleTime: Infinity });
  if (invite.isPending) return <CenteredCardSkeleton />;
  if (invite.isError) {
    return (
      <AuthCard title="Couldn’t check this invite" footer={signInLink}>
        <ErrorState error={invite.error} onRetry={() => void invite.refetch()} />
      </AuthCard>
    );
  }
  if (!invite.data.valid) {
    return (
      <AuthCard
        title="This invite isn’t valid"
        description="The link may have expired, been revoked or already been used. Ask the person who invited you for a new link."
        footer={signInLink}
      >
        <Button asChild variant="outline" className="w-full">
          <Link href="/login">Go to sign in</Link>
        </Button>
      </AuthCard>
    );
  }
  const expires = invite.data.expires_at && <> This invite expires {formatDateTime(invite.data.expires_at)}.</>;
  const claim = invite.data.claim ?? null;
  if (claim) {
    return (
      <AuthCard
        title="Claim your Sonara account"
        description={
          <span data-testid="claim-notice">
            You’re claiming the account “<span className="font-medium text-foreground">{claimName(claim)}</span>” that an administrator set up
            {claim.imported ? " with your imported music" : " for you"}. Choose your username and password to start using it.
            {expires}
          </span>
        }
        footer={signInLink}
      >
        <RegisterForm inviteToken={token} presetEmail={invite.data.email} presetUsername={claim.username} presetDisplayName={claim.display_name} claiming />
      </AuthCard>
    );
  }
  return (
    <AuthCard
      title="You’re invited to Sonara"
      description={
        <>
          Create your account to join as <span className="font-medium text-foreground">{roleLabel(invite.data.role ?? "user")}</span>.{expires}
        </>
      }
      footer={signInLink}
    >
      <RegisterForm inviteToken={token} presetEmail={invite.data.email} />
    </AuthCard>
  );
}
