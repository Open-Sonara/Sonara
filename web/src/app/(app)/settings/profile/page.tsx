"use client";

import { useMutation } from "@tanstack/react-query";
import { LogOut } from "lucide-react";
import { useState, type FormEvent } from "react";
import { toast } from "sonner";
import { DemoReason } from "@/components/demo/demo-reason";
import { SettingsSection } from "@/components/settings/settings-section";
import { TimeZoneSettings } from "@/components/settings/time-zone-settings";
import { Button } from "@/components/ui/button";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { meApi } from "@/lib/api/endpoints";
import { errorMessage, isApiError } from "@/lib/api/errors";
import type { User } from "@/lib/api/types";
import { useAuth, useCurrentUser } from "@/lib/auth/auth-provider";
import { roleLabel } from "@/lib/auth/permissions";
import { useDemoRestriction } from "@/lib/auth/use-demo";
import { formatDate } from "@/lib/utils/format";
import {
  hasErrors,
  validateEmail,
  type FieldErrors,
} from "@/lib/utils/validation";

function ProfileDetails({ user }: { user: User }) {
  const { applyUser } = useAuth();
  const [displayName, setDisplayName] = useState(user.display_name);
  const [email, setEmail] = useState(user.email ?? "");
  const [errors, setErrors] = useState<FieldErrors>({});
  const dirty = displayName !== user.display_name || email !== (user.email ?? "");
  // Demo guests can change their display name, not an email address.
  const emailDemo = useDemoRestriction("account");

  const save = useMutation({
    mutationFn: () => meApi.update(emailDemo ? { display_name: displayName.trim() } : { display_name: displayName.trim(), email: email.trim() || null }),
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
          <FormField
            label="Email"
            optional
            error={errors.email}
            hint={
              emailDemo ? (
                <DemoReason />
              ) : email.trim() && (email.trim() !== (user.email ?? "") || user.email_verified === false) ? (
                "You can sign in with this address. An address you set yourself stays unverified until an administrator confirms it, so single sign-on won't link to it."
              ) : (
                "You can sign in with this address."
              )
            }
          >
            {(control) => <Input {...control} type="email" autoComplete="email" value={email} onChange={(e) => setEmail(e.target.value)} disabled={Boolean(emailDemo)} />}
          </FormField>
        </div>
      </SettingsSection>
    </form>
  );
}

export default function ProfileSettingsPage() {
  const user = useCurrentUser();
  const { signOut, preferences } = useAuth();
  return (
    <div className="grid gap-6">
      {/* Remount when the user record changes so the form resets to saved values. */}
      <ProfileDetails key={`${user.display_name}|${user.email}`} user={user} />
      <TimeZoneSettings key={preferences?.timezone ?? "utc"} />
      <div className="md:hidden">
        <Button variant="outline" className="w-full" onClick={() => void signOut()}>
          <LogOut aria-hidden /> Sign out
        </Button>
      </div>
    </div>
  );
}
