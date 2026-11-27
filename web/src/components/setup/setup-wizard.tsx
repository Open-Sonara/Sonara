"use client";

import { useQueryClient } from "@tanstack/react-query";
import { ShieldAlert } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { LoginForm } from "@/components/auth/login-form";
import { AuthCard } from "@/components/auth/auth-card";
import { SonaraLogo } from "@/components/layout/logo";
import { CenteredCardSkeleton } from "@/components/layout/skeletons";
import { Button } from "@/components/ui/button";
import { queryKeys } from "@/lib/api/query-keys";
import { useAuth, useSetupStatusQuery } from "@/lib/auth/auth-provider";
import { WIZARD_STEPS, resolveSetupView, type WizardStep } from "@/lib/auth/gate";
import { AdminStep } from "./admin-step";
import { AudioStep } from "./audio-step";
import { BackgroundStep } from "./background-step";
import { CompleteStep } from "./complete-step";
import { IntegrationsStep } from "./integrations-step";
import { LibraryStep } from "./library-step";
import { SetupProgress } from "./setup-progress";

function nextStep(step: WizardStep): WizardStep {
  return WIZARD_STEPS[Math.min(WIZARD_STEPS.indexOf(step) + 1, WIZARD_STEPS.length - 1)];
}

function previousStep(step: WizardStep): WizardStep {
  // The administrator step can't be revisited once the account exists.
  return WIZARD_STEPS[Math.max(WIZARD_STEPS.indexOf(step) - 1, 1)];
}

export function SetupWizard() {
  const queryClient = useQueryClient();
  const setup = useSetupStatusQuery();
  const { user, signOut } = useAuth();
  const view = resolveSetupView(setup.data, user);
  const [chosen, setChosen] = useState<WizardStep | null>(null);
  const contentRef = useRef<HTMLDivElement>(null);

  const resumeStep = view.view === "wizard" ? view.step : null;
  // Before the admin exists, only the admin step is possible.
  const step: WizardStep | null =
    view.view !== "wizard" ? null : resumeStep === "admin" ? "admin" : (chosen ?? resumeStep);

  // Move focus to the new step's heading so keyboard and screen reader users follow along.
  const previous = useRef<WizardStep | null>(null);
  useEffect(() => {
    if (step && previous.current && previous.current !== step) {
      contentRef.current?.querySelector<HTMLElement>("[data-step-heading]")?.focus();
      window.scrollTo({ top: 0 });
    }
    previous.current = step;
  }, [step]);

  if (view.view === "loading" || view.view === "done") return <CenteredCardSkeleton />;

  if (view.view === "login") {
    return (
      <AuthCard
        title="Continue setting up Sonara"
        description="An administrator account already exists. Sign in as an administrator to pick up where setup left off."
      >
        <LoginForm
          submitLabel="Sign in and continue"
          onSuccess={() => void queryClient.invalidateQueries({ queryKey: queryKeys.setupStatus })}
        />
      </AuthCard>
    );
  }

  if (view.view === "forbidden") {
    return (
      <AuthCard
        title="Setup needs an administrator"
        description={
          <>
            You’re signed in as <span className="font-medium text-foreground">{user?.username}</span>, who isn’t an
            administrator. Only an administrator can finish setting up this server.
          </>
        }
      >
        <div className="grid justify-items-center gap-4">
          <ShieldAlert className="size-8 text-muted-foreground" aria-hidden />
          <Button variant="outline" onClick={() => void signOut()}>
            Sign out
          </Button>
        </div>
      </AuthCard>
    );
  }

  if (!step || !setup.data) return <CenteredCardSkeleton />;
  const go = (target: WizardStep) => setChosen(target);

  return (
    <div className="min-h-dvh">
      <div
        aria-hidden
        className="pointer-events-none fixed inset-x-0 top-0 h-[420px] bg-[radial-gradient(ellipse_60%_60%_at_50%_0%,color-mix(in_oklab,var(--brand)_10%,transparent),transparent)]"
      />
      <div className="relative mx-auto grid w-full max-w-3xl gap-6 px-4 py-8 sm:py-12">
        <div className="flex items-center justify-between gap-4">
          <SonaraLogo markClassName="size-7" />
          <span className="text-sm text-muted-foreground">Server setup</span>
        </div>
        <SetupProgress current={step} setup={setup.data} onSelect={go} />
        <main ref={contentRef} className="rounded-2xl border bg-card p-5 sm:p-8 animate-fade-in" key={step}>
          {step === "admin" && <AdminStep setup={setup.data} onNext={() => go("library")} />}
          {step === "library" && <LibraryStep onNext={() => go(nextStep("library"))} />}
          {step === "audio" && <AudioStep onNext={() => go(nextStep("audio"))} onBack={() => go(previousStep("audio"))} />}
          {step === "integrations" && (
            <IntegrationsStep onNext={() => go(nextStep("integrations"))} onBack={() => go(previousStep("integrations"))} />
          )}
          {step === "background" && (
            <BackgroundStep onNext={() => go(nextStep("background"))} onBack={() => go(previousStep("background"))} />
          )}
          {step === "complete" && <CompleteStep onBack={() => go(previousStep("complete"))} />}
        </main>
      </div>
    </div>
  );
}
