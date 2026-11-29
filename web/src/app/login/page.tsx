"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { Suspense } from "react";
import { useQuery } from "@tanstack/react-query";
import { KeyRound } from "lucide-react";
import { AuthCard } from "@/components/auth/auth-card";
import { DemoEndedNote, DemoEntry } from "@/components/auth/demo-entry";
import { FormAlert } from "@/components/auth/form-alert";
import { LoginBackground } from "@/components/auth/login-background";
import { LoginForm } from "@/components/auth/login-form";
import { Gate } from "@/components/layout/gate";
import { CenteredCardSkeleton } from "@/components/layout/skeletons";
import { Button } from "@/components/ui/button";
import { authApi, oidcStartUrl, systemApi } from "@/lib/api/endpoints";
import { queryKeys } from "@/lib/api/query-keys";
import { safeNextPath } from "@/lib/auth/gate";
import { oidcErrorMessage } from "@/lib/auth/login-steps";


/** `/login?error=<code>` after single sign-on. */
function SingleSignOnError() {
  const error = oidcErrorMessage(useSearchParams().get("error"));
  if (!error) return null;
  return (
    <FormAlert className="mb-4">
      <span data-testid="sso-error">{error}</span>
    </FormAlert>
  );
}

function SingleSignOn() {
  const params = useSearchParams();
  const oidc = useQuery({ queryKey: queryKeys.oidcStatus, queryFn: authApi.oidc, staleTime: 60_000, retry: false });
  return (
    <>
      {oidc.data?.enabled && (
        <div className="mt-5 grid gap-4">
          <div className="flex items-center gap-3 text-xs text-muted-foreground" aria-hidden>
            <span className="h-px flex-1 bg-border" />
            or
            <span className="h-px flex-1 bg-border" />
          </div>
          {/* A plain link, not a form: the CSP's form-action would also apply to the provider redirect. */}
          <Button asChild variant="outline" size="lg" className="w-full">
            <a href={oidcStartUrl(safeNextPath(params.get("next")) ?? "/")} data-testid="sso-button">
              <KeyRound aria-hidden /> Sign in with {oidc.data.provider_name}
            </a>
          </Button>
        </div>
      )}
    </>
  );
}

function LoginView() {
  const info = useQuery({ queryKey: queryKeys.systemInfo, queryFn: systemApi.info, staleTime: 60_000 });
  return (
    <AuthCard
      title="Sign in to Sonara"
      description="Welcome back."
      backdrop={<LoginBackground />}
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
      {info.data?.maintenance?.enabled && (
        <p className="mb-4 rounded-lg border border-warning/40 bg-warning/10 px-3 py-2.5 text-sm" role="status" data-testid="login-maintenance">
          <span className="font-medium">Down for maintenance.</span> {info.data.maintenance.message || "Only administrators can sign in right now."}
        </p>
      )}
      {/* The gate redirects to ?next= (or home) as soon as the session is stored. */}
      <Suspense>
        <SingleSignOnError />
        <DemoEndedNote />
      </Suspense>
      <DemoEntry />
      <LoginForm />
      <Suspense>
        <SingleSignOn />
      </Suspense>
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
