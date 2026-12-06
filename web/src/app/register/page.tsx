"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useQuery } from "@tanstack/react-query";
import { Suspense } from "react";
import { AuthCard } from "@/components/auth/auth-card";
import { InviteRegistration, signInLink } from "@/components/auth/invite-registration";
import { RegisterForm } from "@/components/auth/register-form";
import { Gate } from "@/components/layout/gate";
import { CenteredCardSkeleton } from "@/components/layout/skeletons";
import { Button } from "@/components/ui/button";
import { ErrorState } from "@/components/ui/states";
import { systemApi } from "@/lib/api/endpoints";
import { queryKeys } from "@/lib/api/query-keys";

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
