"use client";

import { useMutation } from "@tanstack/react-query";
import { useReducer, useState, type FormEvent } from "react";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { PasswordInput } from "@/components/ui/password-field";
import { authApi } from "@/lib/api/endpoints";
import { errorMessage, isApiError, rateLimitMessage } from "@/lib/api/errors";
import type { SessionResponse } from "@/lib/api/types";
import { useAuth } from "@/lib/auth/auth-provider";
import type { FieldErrors } from "@/lib/utils/validation";
import { PASSWORD_STEP, codeError, codeOutcome, loginStep, normalizeCode, twoFactorChallenge } from "@/lib/auth/login-steps";
import { FormAlert } from "./form-alert";
import { useRetryCountdown } from "./use-retry-countdown";

/** Maps login failures to the message shown above the form. */
export function loginErrorMessage(error: unknown): string {
  if (!isApiError(error)) return errorMessage(error, "Couldn’t sign in.");
  switch (error.code) {
    case "invalid_credentials":
      return "That username or password isn’t right.";
    case "account_disabled":
      return "This account has been disabled. Ask an administrator to re-enable it.";
    case "rate_limited":
      return rateLimitMessage(error.retryAfterSeconds);
    default:
      return errorMessage(error, "Couldn’t sign in.");
  }
}

export function LoginForm({
  onSuccess,
  submitLabel = "Sign in",
}: {
  onSuccess?: (session: SessionResponse) => void;
  submitLabel?: string;
}) {
  const { applySession } = useAuth();
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [remember, setRemember] = useState(true);
  const [formError, setFormError] = useState<string | null>(null);
  const [fieldErrors, setFieldErrors] = useState<FieldErrors>({});
  const [secondsLeft, startCountdown] = useRetryCountdown();
  const [step, dispatch] = useReducer(loginStep, PASSWORD_STEP);
  const [code, setCode] = useState("");

  const finish = (session: SessionResponse) => {
    applySession(session);
    onSuccess?.(session);
  };

  const login = useMutation({
    mutationFn: () => authApi.login({ username: username.trim(), password, remember }),
    onSuccess: finish,
    onError: (error) => {
      const challenge = twoFactorChallenge(error);
      if (challenge) {
        // Password accepted; the account wants a second step. "Remember me" travels with the challenge.
        setFormError(null);
        setFieldErrors({});
        setCode("");
        dispatch({ type: "challenge", ...challenge, now: Date.now() });
        return;
      }
      setFormError(loginErrorMessage(error));
      setFieldErrors(isApiError(error) ? error.fieldErrors : {});
      if (isApiError(error) && error.code === "rate_limited") {
        startCountdown(error.retryAfterSeconds ?? 30);
      }
      if (isApiError(error) && error.code === "invalid_credentials") setPassword("");
    },
  });

  const verify = useMutation({
    mutationFn: (challenge: string) => authApi.login2fa({ challenge, code: code.trim() }),
    onSuccess: finish,
    onError: (error) => {
      const outcome = codeOutcome(error);
      if (outcome === "restart") {
        dispatch({ type: "challenge-ended" });
        setPassword("");
        setCode("");
        setFormError(isApiError(error) ? error.message : "This sign-in has expired. Enter your password again.");
        return;
      }
      if (outcome === "rate_limited" && isApiError(error)) {
        startCountdown(error.retryAfterSeconds ?? 60);
        setFormError(rateLimitMessage(error.retryAfterSeconds));
        return;
      }
      setCode("");
      setFormError(isApiError(error) ? error.message : errorMessage(error, "Couldn’t check that code."));
    },
  });

  const submitCode = (event: FormEvent) => {
    event.preventDefault();
    if (step.kind !== "code") return;
    if (Date.now() > step.expiresAt) {
      dispatch({ type: "challenge-ended" });
      setPassword("");
      setFormError("This sign-in has expired. Enter your password again.");
      return;
    }
    const problem = codeError(code, step.recovery);
    setFieldErrors(problem ? { code: problem } : {});
    setFormError(null);
    if (!problem) verify.mutate(step.challenge);
  };

  const submit = (event: FormEvent) => {
    event.preventDefault();
    const errors: FieldErrors = {};
    if (!username.trim()) errors.username = "Enter your username or email.";
    if (!password) errors.password = "Enter your password.";
    setFieldErrors(errors);
    setFormError(null);
    if (Object.keys(errors).length > 0) return;
    login.mutate();
  };

  const locked = secondsLeft > 0;

  if (step.kind === "code") {
    return (
      <form onSubmit={submitCode} className="grid gap-4" noValidate aria-label="Two-factor sign-in" data-testid="two-factor-step">
        <FormAlert>
          {formError}
          {locked && formError && <span className="block text-muted-foreground">You can try again in {secondsLeft}s.</span>}
        </FormAlert>
        <p className="text-sm text-muted-foreground">
          {step.recovery
            ? "Enter one of the recovery codes you saved when you turned on two-factor sign-in. Each code works once."
            : "Open your authenticator app and enter the 6-digit code for Sonara."}
        </p>
        <FormField label={step.recovery ? "Recovery code" : "Authentication code"} error={fieldErrors.code}>
          {(control) => (
            <Input
              {...control}
              key={step.recovery ? "recovery" : "totp"}
              name={step.recovery ? "recovery-code" : "one-time-code"}
              autoComplete={step.recovery ? "off" : "one-time-code"}
              inputMode={step.recovery ? "text" : "numeric"}
              autoCapitalize="none"
              spellCheck={false}
              maxLength={step.recovery ? 64 : 6}
              value={code}
              onChange={(e) => setCode(normalizeCode(e.target.value, step.recovery))}
              className={step.recovery ? undefined : "font-mono tracking-[0.3em]"}
              autoFocus
            />
          )}
        </FormField>
        <Button type="submit" size="lg" className="w-full" disabled={verify.isPending || locked}>
          {verify.isPending ? "Checking…" : locked ? `Try again in ${secondsLeft}s` : "Verify"}
        </Button>
        <div className="flex flex-wrap items-center justify-between gap-2 text-sm">
          {step.methods.includes("recovery") && (
            <button
              type="button"
              className="rounded-sm font-medium text-foreground underline-offset-4 outline-none hover:underline focus-visible:ring-2 focus-visible:ring-ring"
              onClick={() => {
                setCode("");
                setFieldErrors({});
                dispatch({ type: "toggle-recovery" });
              }}
            >
              {step.recovery ? "Use your authenticator app" : "Use a recovery code"}
            </button>
          )}
          <button
            type="button"
            className="rounded-sm text-muted-foreground underline-offset-4 outline-none hover:text-foreground hover:underline focus-visible:ring-2 focus-visible:ring-ring"
            onClick={() => {
              setFormError(null);
              setPassword("");
              dispatch({ type: "back" });
            }}
          >
            Back
          </button>
        </div>
      </form>
    );
  }

  return (
    <form onSubmit={submit} className="grid gap-4" noValidate aria-label="Sign in">
      <FormAlert>
        {formError}
        {locked && formError && <span className="block text-muted-foreground">You can try again in {secondsLeft}s.</span>}
      </FormAlert>
      <FormField label="Username or email" error={fieldErrors.username}>
        {(control) => (
          <Input
            {...control}
            name="username"
            autoComplete="username"
            autoCapitalize="none"
            spellCheck={false}
            value={username}
            onChange={(e) => setUsername(e.target.value)}
            autoFocus
          />
        )}
      </FormField>
      <FormField label="Password" error={fieldErrors.password}>
        {(control) => <PasswordInput {...control} value={password} onChange={setPassword} autoComplete="current-password" />}
      </FormField>
      <div className="flex items-center gap-2">
        <Checkbox id="remember" checked={remember} onCheckedChange={(v) => setRemember(v === true)} />
        <Label htmlFor="remember" className="text-sm font-normal">
          Keep me signed in on this device
        </Label>
      </div>
      <Button type="submit" size="lg" className="w-full" disabled={login.isPending || locked}>
        {login.isPending ? "Signing in…" : locked ? `Try again in ${secondsLeft}s` : submitLabel}
      </Button>
    </form>
  );
}
