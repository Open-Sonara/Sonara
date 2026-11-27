"use client";

import Link from "next/link";
import { useQuery } from "@tanstack/react-query";
import { AuthCard } from "@/components/auth/auth-card";
import { LoginForm } from "@/components/auth/login-form";
import { Gate } from "@/components/layout/gate";
import { CenteredCardSkeleton } from "@/components/layout/skeletons";
import { systemApi } from "@/lib/api/endpoints";
import { queryKeys } from "@/lib/api/query-keys";

function LoginView() {
  const info = useQuery({ queryKey: queryKeys.systemInfo, queryFn: systemApi.info, staleTime: 60_000 });
  return (
    <AuthCard
      title="Sign in to Sonara"
      description="Welcome back."
      footer={
        info.data?.registration_open ? (
          <>
            New here?{" "}
            <Link href="/register" className="font-medium text-foreground underline-offset-4 hover:underline">
              Create an account
            </Link>
          </>
        ) : (
          "Need an account? Ask your server’s administrator for an invite."
        )
      }
    >
      {/* The gate redirects to ?next= (or home) as soon as the session is stored. */}
      <LoginForm />
    </AuthCard>
  );
}

export default function LoginPage() {
  return (
    <Gate area="auth" fallback={<CenteredCardSkeleton />}>
      <LoginView />
    </Gate>
  );
}
