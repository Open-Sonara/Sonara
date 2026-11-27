"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { LogOut } from "lucide-react";
import { useState, type FormEvent } from "react";
import { toast } from "sonner";
import { FormAlert } from "@/components/auth/form-alert";
import { SettingsSection } from "@/components/settings/settings-section";
import { Button } from "@/components/ui/button";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { NewPasswordField, PasswordInput } from "@/components/ui/password-field";
import { Switch } from "@/components/ui/switch";
import { authApi, meApi } from "@/lib/api/endpoints";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { User } from "@/lib/api/types";
import { useAuth, useCurrentUser } from "@/lib/auth/auth-provider";
import { roleLabel } from "@/lib/auth/permissions";
import { formatDate } from "@/lib/utils/format";
import {
  hasErrors,
  validateEmail,
  validatePassword,
  validatePasswordConfirmation,
  type FieldErrors,
} from "@/lib/utils/validation";

function ProfileDetails({ user }: { user: User }) {
  const { applyUser } = useAuth();
  const [displayName, setDisplayName] = useState(user.display_name);
  const [email, setEmail] = useState(user.email ?? "");
  const [errors, setErrors] = useState<FieldErrors>({});
  const dirty = displayName !== user.display_name || email !== (user.email ?? "");

  const save = useMutation({
    mutationFn: () => meApi.update({ display_name: displayName.trim(), email: email.trim() || null }),
    onSuccess: (updated) => {
      applyUser(updated);
      setErrors({});
      toast.success("Profile saved");
    },
    onError: (error) => {
      if (isApiError(error) && Object.keys(error.fields).length) setErrors(error.fieldErrors);
      else if (isApiError(error) && error.code === "conflict") setErrors({ email: error.message });
      toast.error(errorMessage(error, "Couldn’t save your profile."));
    },
  });

  const submit = (event: FormEvent) => {
    event.preventDefault();
    const next: FieldErrors = {};
    if (!displayName.trim()) next.display_name = "Enter a display name.";
    else if (displayName.trim().length > 64) next.display_name = "Use at most 64 characters.";
    const emailError = validateEmail(email);
    if (emailError) next.email = emailError;
    setErrors(next);
    if (!hasErrors(next)) save.mutate();
  };

  return (
    <form onSubmit={submit} noValidate>
      <SettingsSection
        title="Profile"
        description={
          <>
            Signed in as <span className="font-mono text-foreground">@{user.username}</span> ·{" "}
            {user.roles.map(roleLabel).join(", ")} · member since {formatDate(user.created_at)}
          </>
        }
        footer={
          <>
            {dirty && (
              <Button
                type="button"
                variant="ghost"
                onClick={() => {
                  setDisplayName(user.display_name);
                  setEmail(user.email ?? "");
                  setErrors({});
                }}
              >
                Discard
              </Button>
            )}
            <Button type="submit" disabled={!dirty || save.isPending}>
              {save.isPending ? "Saving…" : "Save profile"}
            </Button>
          </>
        }
      >
        <div className="grid gap-4 sm:grid-cols-2">
          <FormField label="Display name" error={errors.display_name}>
            {(control) => <Input {...control} autoComplete="name" value={displayName} onChange={(e) => setDisplayName(e.target.value)} />}
          </FormField>
          <FormField label="Email" optional error={errors.email} hint="You can sign in with this address.">
            {(control) => <Input {...control} type="email" autoComplete="email" value={email} onChange={(e) => setEmail(e.target.value)} />}
          </FormField>
        </div>
      </SettingsSection>
    </form>
  );
}

function HistorySetting({ user }: { user: User }) {
  const { applyUser } = useAuth();
  const toggle = useMutation({
    mutationFn: (history_enabled: boolean) => meApi.update({ history_enabled }),
    onSuccess: (updated) => {
      applyUser(updated);
      toast.success(updated.history_enabled ? "Listening history is on" : "Listening history is off");
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t change history collection.")),
  });
  return (
    <SettingsSection title="Privacy">
      <SwitchRow
        className="py-0"
        title="Collect listening history"
        description="When on, Sonara records what you play to power Recently Played and statistics in later phases. When off, nothing new is recorded."
        control={(p) => (
          <Switch {...p} checked={toggle.isPending ? toggle.variables : user.history_enabled} disabled={toggle.isPending} onCheckedChange={(v) => toggle.mutate(v)} />
        )}
      />
    </SettingsSection>
  );
}

function ChangePassword({ user }: { user: User }) {
  const queryClient = useQueryClient();
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [confirm, setConfirm] = useState("");
  const [errors, setErrors] = useState<FieldErrors>({});
  const [formError, setFormError] = useState<string | null>(null);

  const change = useMutation({
    mutationFn: () => authApi.changePassword({ current_password: current, new_password: next }),
    onSuccess: () => {
      setCurrent("");
      setNext("");
      setConfirm("");
      setErrors({});
      setFormError(null);
      void queryClient.invalidateQueries({ queryKey: queryKeys.sessions });
      toast.success("Password changed. Your other sessions were signed out.");
    },
    onError: (error) => {
      if (isApiError(error)) {
        if (error.code === "invalid_credentials" || (error.status === 400 && !Object.keys(error.fields).length)) {
          setErrors({ current_password: "Your current password isn’t right." });
          setFormError(null);
          return;
        }
        if (Object.keys(error.fields).length) {
          const mapped = error.fieldErrors;
          setErrors({ ...mapped, ...(mapped.new_password ? { password: mapped.new_password } : {}) });
          return;
        }
      }
      setFormError(errorMessage(error, "Couldn’t change your password."));
    },
  });

  const submit = (event: FormEvent) => {
    event.preventDefault();
    const e: FieldErrors = {};
    if (!current) e.current_password = "Enter your current password.";
    const pw = validatePassword(next, user.username);
    if (pw) e.password = pw;
    const cf = validatePasswordConfirmation(next, confirm);
    if (cf) e.confirm_password = cf;
    if (!pw && next === current) e.password = "Choose a password different from the current one.";
    setErrors(e);
    setFormError(null);
    if (!hasErrors(e)) change.mutate();
  };

  return (
    <form onSubmit={submit} noValidate>
      <SettingsSection
        title="Password"
        description="Changing your password signs out every other device."
        footer={
          <Button type="submit" disabled={change.isPending}>
            {change.isPending ? "Changing…" : "Change password"}
          </Button>
        }
      >
        <FormAlert>{formError}</FormAlert>
        <div className="grid gap-4 sm:grid-cols-2">
          <FormField label="Current password" error={errors.current_password} className="sm:col-span-2 sm:max-w-sm">
            {(control) => <PasswordInput {...control} value={current} onChange={setCurrent} autoComplete="current-password" />}
          </FormField>
          <NewPasswordField label="New password" value={next} onChange={setNext} username={user.username} error={errors.password} />
          <FormField label="Confirm new password" error={errors.confirm_password}>
            {(control) => <PasswordInput {...control} value={confirm} onChange={setConfirm} autoComplete="new-password" />}
          </FormField>
        </div>
      </SettingsSection>
    </form>
  );
}

export default function ProfileSettingsPage() {
  const user = useCurrentUser();
  const { signOut } = useAuth();
  return (
    <div className="grid gap-6">
      {/* Remount when the user record changes so the form resets to saved values. */}
      <ProfileDetails key={`${user.display_name}|${user.email}`} user={user} />
      <HistorySetting user={user} />
      <ChangePassword user={user} />
      <div className="md:hidden">
        <Button variant="outline" className="w-full" onClick={() => void signOut()}>
          <LogOut aria-hidden /> Sign out
        </Button>
      </div>
    </div>
  );
}
