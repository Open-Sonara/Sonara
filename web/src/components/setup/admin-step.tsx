"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { toast } from "sonner";
import { FormAlert } from "@/components/auth/form-alert";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { NewPasswordField, PasswordInput } from "@/components/ui/password-field";
import { setupApi } from "@/lib/api/endpoints";
import { errorMessage, isApiError, rateLimitMessage } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { SetupStatus } from "@/lib/api/types";
import { useAuth } from "@/lib/auth/auth-provider";
import { hasErrors, validateAccountForm, type FieldErrors } from "@/lib/utils/validation";
import { StepFooter, StepHeader } from "./step-layout";

export function AdminStep({ setup, onNext }: { setup: SetupStatus; onNext: () => void }) {
  const queryClient = useQueryClient();
  const { applySession } = useAuth();
  const [username, setUsername] = useState("");
  const [displayName, setDisplayName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [setupToken, setSetupToken] = useState("");
  const [errors, setErrors] = useState<FieldErrors>({});
  const [formError, setFormError] = useState<string | null>(null);

  const create = useMutation({
    mutationFn: () =>
      setupApi.createAdmin({
        username: username.trim().toLowerCase(),
        password,
        display_name: displayName.trim() || username.trim(),
        email: email.trim() || null,
        setup_token: setup.requires_setup_token ? setupToken.trim() || null : null,
      }),
    onSuccess: async (session) => {
      applySession(session);
      await queryClient.invalidateQueries({ queryKey: queryKeys.setupStatus });
      toast.success("Administrator account created");
      onNext();
    },
    onError: async (error) => {
      if (!isApiError(error)) {
        setFormError(errorMessage(error));
        return;
      }
      if (error.code === "setup_admin_exists") {
        toast.info("An administrator already exists. Sign in to continue setup.");
        await queryClient.invalidateQueries({ queryKey: queryKeys.setupStatus });
        return;
      }
      if (error.status === 403 && setup.requires_setup_token) {
        setErrors({ setup_token: error.message || "That setup token isn’t valid." });
        return;
      }
      if (error.code === "rate_limited") {
        setFormError(rateLimitMessage(error.retryAfterSeconds));
        return;
      }
      setErrors(error.fieldErrors);
      setFormError(Object.keys(error.fields).length > 0 ? null : error.message);
    },
  });

  const submit = (event: FormEvent) => {
    event.preventDefault();
    setFormError(null);
    const next = validateAccountForm({
      username,
      password,
      confirmPassword: confirm,
      email,
      displayName,
    });
    if (setup.requires_setup_token && !setupToken.trim()) next.setup_token = "Enter the setup token from the server logs.";
    setErrors(next);
    if (hasErrors(next)) return;
    create.mutate();
  };

  return (
    <form onSubmit={submit} noValidate className="grid gap-6">
      <StepHeader
        title="Create the administrator"
        description="This account manages Sonara: users, library folders and server settings. You can invite others afterwards."
      />
      <FormAlert>{formError}</FormAlert>
      <div className="grid gap-4 sm:grid-cols-2">
        <FormField label="Username" error={errors.username} hint="3–32 characters: letters, numbers, . _ -">
          {(control) => (
            <Input
              {...control}
              autoComplete="username"
              autoCapitalize="none"
              spellCheck={false}
              value={username}
              onChange={(e) => setUsername(e.target.value)}
              autoFocus
            />
          )}
        </FormField>
        <FormField label="Display name" optional error={errors.display_name} hint="Shown in the app. Defaults to the username.">
          {(control) => <Input {...control} autoComplete="name" value={displayName} onChange={(e) => setDisplayName(e.target.value)} />}
        </FormField>
        <FormField label="Email" optional error={errors.email} className="sm:col-span-2" hint="Lets you sign in with your email address.">
          {(control) => <Input {...control} type="email" autoComplete="email" value={email} onChange={(e) => setEmail(e.target.value)} />}
        </FormField>
        <NewPasswordField value={password} onChange={setPassword} username={username} error={errors.password} />
        <FormField label="Confirm password" error={errors.confirm_password}>
          {(control) => <PasswordInput {...control} value={confirm} onChange={setConfirm} autoComplete="new-password" />}
        </FormField>
        {setup.requires_setup_token && (
          <FormField
            label="Setup token"
            error={errors.setup_token}
            className="sm:col-span-2"
            hint="This server requires a one-time setup token. It is printed in the API container’s logs at startup."
          >
            {(control) => (
              <Input {...control} className="font-mono" autoComplete="one-time-code" spellCheck={false} value={setupToken} onChange={(e) => setSetupToken(e.target.value)} />
            )}
          </FormField>
        )}
      </div>
      <StepFooter primaryLabel="Create administrator" busy={create.isPending} busyLabel="Creating…" />
    </form>
  );
}
