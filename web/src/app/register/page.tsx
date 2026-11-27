"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useQuery } from "@tanstack/react-query";
import { Suspense } from "react";
import { AuthCard } from "@/components/auth/auth-card";
import { RegisterForm } from "@/components/auth/register-form";
import { Gate } from "@/components/layout/gate";
import { CenteredCardSkeleton } from "@/components/layout/skeletons";
import { Button } from "@/components/ui/button";
import { ErrorState } from "@/components/ui/states";
import { authApi, systemApi } from "@/lib/api/endpoints";
import { queryKeys } from "@/lib/api/query-keys";
import { roleLabel } from "@/lib/auth/permissions";
import { formatDateTime } from "@/lib/utils/format";

const signInLink = (
  <>
    Already have an account?{" "}
    <Link href="/login" className="font-medium text-foreground underline-offset-4 hover:underline">
      Sign in
    </Link>
  </>
);

function InviteRegistration({ token }: { token: string }) {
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
  return (
    <AuthCard
      title="You’re invited to Sonara"
      description={
        <>
          Create your account to join as <span className="font-medium text-foreground">{roleLabel(invite.data.role ?? "user")}</span>.
          {invite.data.expires_at && <> This invite expires {formatDateTime(invite.data.expires_at)}.</>}
        </>
      }
      footer={signInLink}
    >
      <RegisterForm inviteToken={token} presetEmail={invite.data.email} />
    </AuthCard>
  );
}

function OpenRegistration() {
  const info = useQuery({ queryKey: queryKeys.systemInfo, queryFn: systemApi.info, staleTime: 60_000 });
  if (info.isPending) return <CenteredCardSkeleton />;
  if (info.isError) {
    return (
      <AuthCard title="Create an account" footer={signInLink}>
        <ErrorState error={info.error} onRetry={() => void info.refetch()} />
      </AuthCard>
    );
  }
  if (!info.data.registration_open) {
    return (
      <AuthCard
        title="Registration is invite-only"
        description="This server doesn’t accept public sign-ups. Ask an administrator to send you an invite link."
        footer={signInLink}
      >
        <Button asChild variant="outline" className="w-full">
          <Link href="/login">Go to sign in</Link>
        </Button>
      </AuthCard>
    );
  }
  return (
    <AuthCard title="Create your account" description="Join this Sonara server." footer={signInLink}>
      <RegisterForm inviteToken={null} presetEmail={null} />
    </AuthCard>
  );
}

function RegisterView() {
  const token = useSearchParams().get("invite");
  return token ? <InviteRegistration token={token} /> : <OpenRegistration />;
}

export default function RegisterPage() {
  return (
    <Gate area="auth" fallback={<CenteredCardSkeleton />}>
      <Suspense fallback={<CenteredCardSkeleton />}>
        <RegisterView />
      </Suspense>
    </Gate>
  );
}
