"use client";

import { useMutation } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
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

  const login = useMutation({
    mutationFn: () => authApi.login({ username: username.trim(), password, remember }),
    onSuccess: (session) => {
      applySession(session);
      onSuccess?.(session);
    },
    onError: (error) => {
      setFormError(loginErrorMessage(error));
      setFieldErrors(isApiError(error) ? error.fieldErrors : {});
      if (isApiError(error) && error.code === "rate_limited") {
        startCountdown(error.retryAfterSeconds ?? 30);
      }
      if (isApiError(error) && error.code === "invalid_credentials") setPassword("");
    },
  });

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
