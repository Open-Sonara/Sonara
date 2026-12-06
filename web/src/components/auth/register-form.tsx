"use client";

import { useMutation } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { Button } from "@/components/ui/button";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { NewPasswordField, PasswordInput } from "@/components/ui/password-field";
import { authApi } from "@/lib/api/endpoints";
import { errorMessage, isApiError, rateLimitMessage } from "@/lib/api/errors";
import { useAuth } from "@/lib/auth/auth-provider";
import { hasErrors, validateAccountForm, type FieldErrors } from "@/lib/utils/validation";
import { FormAlert } from "./form-alert";
import { useRetryCountdown } from "./use-retry-countdown";

/**
 * Creating an account, or (`claiming`, Phase 38) taking over the inactive account a claim invitation is bound to: its
 * username and display name come pre-filled and can be changed.
 */
export function RegisterForm({
  inviteToken,
  presetEmail,
  presetUsername = null,
  presetDisplayName = null,
  claiming = false,
}: {
  inviteToken: string | null;
  presetEmail: string | null;
  presetUsername?: string | null;
  presetDisplayName?: string | null;
  claiming?: boolean;
}) {
  const { applySession } = useAuth();
  const [username, setUsername] = useState(presetUsername ?? "");
  const [displayName, setDisplayName] = useState(presetDisplayName ?? "");
  const [email, setEmail] = useState(presetEmail ?? "");
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [errors, setErrors] = useState<FieldErrors>({});
  const [formError, setFormError] = useState<string | null>(null);
  const [secondsLeft, startCountdown] = useRetryCountdown();

  const register = useMutation({
    mutationFn: () =>
      authApi.register({
        username: username.trim().toLowerCase(),
        password,
        display_name: displayName.trim() || null,
        email: email.trim() || null,
        invite_token: inviteToken,
      }),
    onSuccess: (session) => applySession(session),
    onError: (error) => {
      if (!isApiError(error)) {
        setFormError(errorMessage(error));
        return;
      }
      switch (error.code) {
        case "registration_closed":
          setFormError(
            inviteToken
              ? "This invite can no longer be used. Ask your administrator for a new one."
              : "Registration is closed on this server. Ask an administrator for an invite.",
          );
          return;
        case "conflict":
          setErrors(Object.keys(error.fields).length ? error.fieldErrors : { username: error.message || "That username is taken." });
          return;
        case "rate_limited":
          setFormError(rateLimitMessage(error.retryAfterSeconds));
          startCountdown(error.retryAfterSeconds ?? 30);
          return;
        default:
          setErrors(error.fieldErrors);
          setFormError(Object.keys(error.fields).length ? null : error.message);
      }
    },
  });

  const submit = (event: FormEvent) => {
    event.preventDefault();
    setFormError(null);
    const next = validateAccountForm({ username, password, confirmPassword: confirm, email, displayName });
    setErrors(next);
    if (!hasErrors(next)) register.mutate();
  };

  const locked = secondsLeft > 0;

  return (
    <form onSubmit={submit} noValidate className="grid gap-4" aria-label={claiming ? "Claim account" : "Create account"}>
      <FormAlert>{formError}</FormAlert>
      <FormField label="Username" error={errors.username} hint="3–32 characters: letters, numbers, . _ -">
        {(control) => (
          <Input {...control} autoComplete="username" autoCapitalize="none" spellCheck={false} value={username} onChange={(e) => setUsername(e.target.value)} autoFocus />
        )}
      </FormField>
      <FormField label="Display name" optional error={errors.display_name}>
        {(control) => <Input {...control} autoComplete="name" value={displayName} onChange={(e) => setDisplayName(e.target.value)} />}
      </FormField>
      <FormField label="Email" optional error={errors.email}>
        {(control) => <Input {...control} type="email" autoComplete="email" value={email} onChange={(e) => setEmail(e.target.value)} />}
      </FormField>
      <NewPasswordField value={password} onChange={setPassword} username={username} error={errors.password} />
      <FormField label="Confirm password" error={errors.confirm_password}>
        {(control) => <PasswordInput {...control} value={confirm} onChange={setConfirm} autoComplete="new-password" />}
      </FormField>
      <Button type="submit" size="lg" className="w-full" disabled={register.isPending || locked}>
        {register.isPending ? (claiming ? "Claiming account…" : "Creating account…") : locked ? `Try again in ${secondsLeft}s` : claiming ? "Claim account" : "Create account"}
      </Button>
    </form>
  );
}
