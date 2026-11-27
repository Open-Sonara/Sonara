"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Mail, TriangleAlert } from "lucide-react";
import { useState, type FormEvent } from "react";
import { toast } from "sonner";
import { PageIntro, SettingsSection } from "@/components/settings/settings-section";
import { RequirePermission } from "@/components/settings/settings-nav";
import { useRoles } from "@/components/settings/user-dialogs";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { CopyButton } from "@/components/ui/copy-button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { NumberInput, SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { invitesApi } from "@/lib/api/endpoints";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { CreateInviteResponse, Invite, InviteStatus } from "@/lib/api/types";
import { roleLabel } from "@/lib/auth/permissions";
import { formatDateTime, formatRelativeTime } from "@/lib/utils/format";
import { hasErrors, validateEmail, validateIntegerRange, type FieldErrors } from "@/lib/utils/validation";

const EXPIRY_PRESETS = [
  { value: "24", label: "24 hours" },
  { value: "72", label: "3 days" },
  { value: "168", label: "7 days" },
  { value: "720", label: "30 days" },
  { value: "custom", label: "Custom…" },
];

const STATUS_BADGE: Record<InviteStatus, { label: string; variant: "default" | "secondary" | "outline" | "destructive" }> = {
  pending: { label: "Pending", variant: "default" },
  used: { label: "Used", variant: "secondary" },
  expired: { label: "Expired", variant: "outline" },
  revoked: { label: "Revoked", variant: "outline" },
};

function CreateInviteForm({ onCreated }: { onCreated: (result: CreateInviteResponse) => void }) {
  const queryClient = useQueryClient();
  const roles = useRoles();
  const [role, setRole] = useState("user");
  const [email, setEmail] = useState("");
  const [expiry, setExpiry] = useState("72");
  const [customHours, setCustomHours] = useState(48);
  const [errors, setErrors] = useState<FieldErrors>({});

  const create = useMutation({
    mutationFn: () =>
      invitesApi.create({
        role,
        email: email.trim() || null,
        expires_in_hours: expiry === "custom" ? customHours : Number(expiry),
      }),
    onSuccess: (result) => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.invites });
      setEmail("");
      setErrors({});
      onCreated(result);
    },
    onError: (error) => {
      if (isApiError(error) && Object.keys(error.fields).length) setErrors(error.fieldErrors);
      toast.error(errorMessage(error, "Couldn’t create the invite."));
    },
  });

  const submit = (event: FormEvent) => {
    event.preventDefault();
    const next: FieldErrors = {};
    const e = validateEmail(email);
    if (e) next.email = e;
    if (expiry === "custom") {
      const h = validateIntegerRange(customHours, 1, 720, "number of hours");
      if (h) next.expires_in_hours = h;
    }
    setErrors(next);
    if (!hasErrors(next)) create.mutate();
  };

  const roleOptions = (roles.data?.items ?? [{ code: "user", name: "User" }]).map((r) => ({ value: r.code, label: r.name || roleLabel(r.code) }));

  return (
    <form onSubmit={submit} noValidate>
      <SettingsSection
        title="Create an invite"
        description="Generates a one-time link. Anyone with the link can create an account with the chosen role until it expires."
        footer={
          <Button type="submit" disabled={create.isPending}>
            {create.isPending ? "Creating…" : "Create invite link"}
          </Button>
        }
      >
        <div className="grid gap-4 sm:grid-cols-3">
          <FormField label="Role" error={errors.role}>
            {(control) => <SelectField {...control} value={role} onValueChange={setRole} options={roleOptions} />}
          </FormField>
          <FormField label="Expires after" error={expiry === "custom" ? undefined : errors.expires_in_hours}>
            {(control) => <SelectField {...control} value={expiry} onValueChange={setExpiry} options={EXPIRY_PRESETS} />}
          </FormField>
          {expiry === "custom" ? (
            <FormField label="Hours" error={errors.expires_in_hours} hint="1–720">
              {(control) => <NumberInput {...control} value={customHours} onValueChange={setCustomHours} suffix="hours" />}
            </FormField>
          ) : (
            <div className="hidden sm:block" />
          )}
          <FormField label="Email" optional error={errors.email} className="sm:col-span-3" hint="Pre-fills the registration form. Sonara doesn’t send email.">
            {(control) => <Input {...control} type="email" autoComplete="off" value={email} onChange={(e) => setEmail(e.target.value)} />}
          </FormField>
        </div>
      </SettingsSection>
    </form>
  );
}

function InviteLinkDialog({ result, onOpenChange }: { result: CreateInviteResponse | null; onOpenChange: (open: boolean) => void }) {
  const link = result && typeof window !== "undefined" ? new URL(result.path, window.location.origin).toString() : "";
  return (
    <Dialog open={Boolean(result)} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>Invite link created</DialogTitle>
          <DialogDescription>
            Send this link to the person you’re inviting as {roleLabel(result?.invite.role ?? "user")}. It expires{" "}
            {formatDateTime(result?.invite.expires_at)}.
          </DialogDescription>
        </DialogHeader>
        <div className="flex items-start gap-2 rounded-lg border border-warning/40 bg-warning/10 p-3 text-sm">
          <TriangleAlert className="mt-0.5 size-4 shrink-0 text-warning" aria-hidden />
          <p>This link is shown only once. Copy it now; Sonara stores only a hash of the token.</p>
        </div>
        <div className="grid gap-2">
          <Input readOnly value={link} aria-label="Invite link" className="font-mono text-xs" onFocus={(e) => e.currentTarget.select()} data-testid="invite-link" />
          <CopyButton value={link} label="Copy link" className="justify-self-start" />
        </div>
        <DialogFooter>
          <Button onClick={() => onOpenChange(false)}>Done</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function InvitesAdmin() {
  const queryClient = useQueryClient();
  const invites = useQuery({ queryKey: queryKeys.invites, queryFn: invitesApi.list });
  const [created, setCreated] = useState<CreateInviteResponse | null>(null);
  const [revoking, setRevoking] = useState<Invite | null>(null);

  const revoke = async (invite: Invite) => {
    try {
      await invitesApi.revoke(invite.id);
      toast.success("Invite revoked");
      void queryClient.invalidateQueries({ queryKey: queryKeys.invites });
    } catch (error) {
      toast.error(errorMessage(error, "Couldn’t revoke the invite."));
      throw error;
    }
  };

  const items = invites.data ? [...invites.data.items].sort((a, b) => b.created_at.localeCompare(a.created_at)) : [];

  return (
    <div className="grid gap-6">
      <PageIntro title="Invites" description="Invite people to create their own accounts, with a role you choose." />
      <CreateInviteForm onCreated={setCreated} />
      <SettingsSection title="Invites">
        {invites.isPending ? (
          <ListSkeleton rows={3} />
        ) : invites.isError ? (
          <ErrorState error={invites.error} title="Couldn’t load invites" onRetry={() => void invites.refetch()} />
        ) : items.length === 0 ? (
          <EmptyState icon={Mail} title="No invites yet" description="Invites you create appear here with their status." />
        ) : (
          <ul className="divide-y rounded-xl border" aria-label="Invites">
            {items.map((invite) => {
              const badge = STATUS_BADGE[invite.status] ?? STATUS_BADGE.pending;
              return (
                <li key={invite.id} className="flex items-start gap-3 p-3 sm:items-center">
                  <div className="grid min-w-0 flex-1 gap-0.5">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="text-sm font-medium">{roleLabel(invite.role)}</span>
                      <Badge variant={badge.variant}>{badge.label}</Badge>
                      {invite.email && <span className="truncate text-xs text-muted-foreground">{invite.email}</span>}
                    </div>
                    <span className="text-xs text-muted-foreground">
                      Created {formatRelativeTime(invite.created_at)}
                      {invite.created_by ? ` by @${invite.created_by.username}` : ""} ·{" "}
                      {invite.status === "used"
                        ? `used ${formatRelativeTime(invite.used_at)}${invite.used_by ? ` by @${invite.used_by.username}` : ""}`
                        : invite.status === "revoked"
                          ? `revoked ${formatRelativeTime(invite.revoked_at)}`
                          : invite.status === "expired"
                            ? `expired ${formatRelativeTime(invite.expires_at)}`
                            : `expires ${formatRelativeTime(invite.expires_at)}`}
                    </span>
                  </div>
                  {invite.status === "pending" && (
                    <Button variant="outline" size="sm" onClick={() => setRevoking(invite)}>
                      Revoke
                    </Button>
                  )}
                </li>
              );
            })}
          </ul>
        )}
      </SettingsSection>
      <InviteLinkDialog result={created} onOpenChange={(open) => !open && setCreated(null)} />
      <ConfirmDialog
        open={Boolean(revoking)}
        onOpenChange={(open) => !open && setRevoking(null)}
        title="Revoke this invite?"
        description="The link stops working immediately. Accounts already created with it are not affected."
        confirmLabel="Revoke invite"
        destructive
        onConfirm={() => (revoking ? revoke(revoking) : undefined)}
      />
    </div>
  );
}

export default function InvitesSettingsPage() {
  return (
    <RequirePermission permission="users.manage">
      <InvitesAdmin />
    </RequirePermission>
  );
}
