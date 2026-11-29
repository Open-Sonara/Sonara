"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CheckCircle2, Copy, Download, KeyRound, Link2, ShieldCheck, Unlink } from "lucide-react";
import { useSearchParams } from "next/navigation";
import { Suspense, useState, type FormEvent } from "react";
import { toast } from "sonner";
import { FormAlert } from "@/components/auth/form-alert";
import { DemoAware } from "@/components/demo/demo-reason";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { NewPasswordField, PasswordInput } from "@/components/ui/password-field";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { authApi } from "@/lib/api/endpoints";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { User } from "@/lib/api/types";
import { useAuth, useCurrentUser } from "@/lib/auth/auth-provider";
import { codeError, normalizeCode } from "@/lib/auth/login-steps";
import { useDemoRestriction } from "@/lib/auth/use-demo";
import { formatDate, formatDateTime } from "@/lib/utils/format";
import { hasErrors, validatePassword, validatePasswordConfirmation, type FieldErrors } from "@/lib/utils/validation";
import { PageIntro, SettingsSection } from "./settings-section";

/** A field message from a 422, or the error's own message. */
function fieldMessage(error: unknown, field: string, fallback: string): string {
  if (isApiError(error)) {
    const first = error.fields[field]?.[0];
    if (first) return field === "password" && first === "is incorrect" ? "That password isn’t right." : first.charAt(0).toUpperCase() + first.slice(1) + ".";
  }
  return errorMessage(error, fallback);
}

// ----- password ------------------------------------------------------------------------------------------

function PasswordSection({ user }: { user: User }) {
  const queryClient = useQueryClient();
  const { refetchMe } = useAuth();
  const hasPassword = user.password_set !== false;
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [confirm, setConfirm] = useState("");
  const [errors, setErrors] = useState<FieldErrors>({});
  const [formError, setFormError] = useState<string | null>(null);
  const demo = useDemoRestriction("account");

  const change = useMutation({
    mutationFn: () => authApi.changePassword(hasPassword ? { current_password: current, new_password: next } : { new_password: next }),
    onSuccess: () => {
      setCurrent("");
      setNext("");
      setConfirm("");
      setErrors({});
      setFormError(null);
      void queryClient.invalidateQueries({ queryKey: queryKeys.sessions });
      if (!hasPassword) refetchMe();
      toast.success(hasPassword ? "Password changed. Your other sessions were signed out." : "Password set. You can now sign in with it too.");
    },
    onError: (error) => {
      if (isApiError(error)) {
        if (error.code === "invalid_credentials" || (error.status === 400 && !Object.keys(error.fields).length)) {
          setErrors({ current_password: "Your current password isn’t right." });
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
    if (hasPassword && !current) e.current_password = "Enter your current password.";
    const pw = validatePassword(next, user.username);
    if (pw) e.password = pw;
    const cf = validatePasswordConfirmation(next, confirm);
    if (cf) e.confirm_password = cf;
    if (hasPassword && !pw && next === current) e.password = "Choose a password different from the current one.";
    setErrors(e);
    setFormError(null);
    if (!hasErrors(e)) change.mutate();
  };

  return (
    <form onSubmit={submit} noValidate>
      <SettingsSection
        title={hasPassword ? "Password" : "Set a password"}
        description={
          hasPassword
            ? "Changing your password signs out every other device."
            : "You sign in through single sign-on. Set a password to also sign in directly, or to unlink your identity provider."
        }
        footer={
          <DemoAware feature="account" className="justify-end">
            {(demo) => (
              <Button type="submit" disabled={change.isPending || demo.disabled} aria-describedby={demo["aria-describedby"]} data-testid="password-submit">
                {change.isPending ? "Saving…" : hasPassword ? "Change password" : "Set password"}
              </Button>
            )}
          </DemoAware>
        }
      >
        <FormAlert>{formError}</FormAlert>
        <fieldset disabled={Boolean(demo)} className="m-0 grid min-w-0 gap-4 border-0 p-0 sm:grid-cols-2">
          {hasPassword && (
            <FormField label="Current password" error={errors.current_password} className="sm:col-span-2 sm:max-w-sm">
              {(control) => <PasswordInput {...control} value={current} onChange={setCurrent} autoComplete="current-password" />}
            </FormField>
          )}
          <NewPasswordField label="New password" value={next} onChange={setNext} username={user.username} error={errors.password} />
          <FormField label="Confirm new password" error={errors.confirm_password}>
            {(control) => <PasswordInput {...control} value={confirm} onChange={setConfirm} autoComplete="new-password" />}
          </FormField>
        </fieldset>
      </SettingsSection>
    </form>
  );
}

// ----- two-factor ----------------------------------------------------------------------------------------

function RecoveryCodes({ codes, note }: { codes: string[]; note?: string }) {
  const text = codes.join("\n");
  return (
    <div className="grid gap-3" data-testid="recovery-codes">
      <p className="text-sm text-muted-foreground">
        Save these recovery codes somewhere safe. Each one signs you in once if you lose your phone. They won’t be shown again.
        {note ? ` ${note}` : ""}
      </p>
      <ol className="grid grid-cols-2 gap-2 rounded-xl border bg-muted/40 p-3 font-mono text-sm">
        {codes.map((c) => (
          <li key={c} data-testid="recovery-code">
            {c}
          </li>
        ))}
      </ol>
      <div className="flex flex-wrap gap-2">
        <Button
          type="button"
          variant="outline"
          size="sm"
          onClick={() => {
            void navigator.clipboard.writeText(text).then(
              () => toast.success("Recovery codes copied"),
              () => toast.error("Couldn’t copy. Select the codes and copy them by hand."),
            );
          }}
        >
          <Copy aria-hidden /> Copy
        </Button>
        <Button
          type="button"
          variant="outline"
          size="sm"
          onClick={() => {
            const url = URL.createObjectURL(new Blob([`Sonara recovery codes\n\n${text}\n`], { type: "text/plain" }));
            const a = document.createElement("a");
            a.href = url;
            a.download = "sonara-recovery-codes.txt";
            a.click();
            setTimeout(() => URL.revokeObjectURL(url), 5_000);
          }}
        >
          <Download aria-hidden /> Download
        </Button>
      </div>
    </div>
  );
}

type SetupStage = { stage: "password" } | { stage: "scan"; secret: string; qr: string } | { stage: "codes"; codes: string[] };

function TwoFactorSetupDialog({ open, onOpenChange }: { open: boolean; onOpenChange: (open: boolean) => void }) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-md" data-testid="two-factor-setup">
        {open && <TwoFactorSetupBody onDone={() => onOpenChange(false)} />}
      </DialogContent>
    </Dialog>
  );
}

function TwoFactorSetupBody({ onDone }: { onDone: () => void }) {
  const queryClient = useQueryClient();
  const { refetchMe } = useAuth();
  const [stage, setStage] = useState<SetupStage>({ stage: "password" });
  const [password, setPassword] = useState("");
  const [code, setCode] = useState("");
  const [error, setError] = useState<string | null>(null);
  const start = useMutation({
    mutationFn: () => authApi.twoFactorSetup(password),
    onSuccess: (s) => {
      setError(null);
      setPassword("");
      setStage({ stage: "scan", secret: s.secret, qr: s.qr_svg });
    },
    onError: (e) => setError(fieldMessage(e, "password", "Couldn’t start the setup.")),
  });
  const enable = useMutation({
    mutationFn: () => authApi.twoFactorEnable(code),
    onSuccess: (r) => {
      setError(null);
      setStage({ stage: "codes", codes: r.recovery_codes });
      void queryClient.invalidateQueries({ queryKey: queryKeys.twoFactor });
      void queryClient.invalidateQueries({ queryKey: queryKeys.sessions });
      refetchMe();
    },
    onError: (e) => setError(fieldMessage(e, "code", "Couldn’t turn on two-factor sign-in.")),
  });
  return (
    <>
        <DialogHeader>
          <DialogTitle>{stage.stage === "codes" ? "Two-factor sign-in is on" : "Turn on two-factor sign-in"}</DialogTitle>
          <DialogDescription>
            {stage.stage === "password"
              ? "Confirm it’s you with your password."
              : stage.stage === "scan"
                ? "Scan the code with an authenticator app (such as Aegis, 2FAS, Google Authenticator or 1Password), then enter the 6-digit code it shows."
                : "From now on, signing in asks for a code from your app."}
          </DialogDescription>
        </DialogHeader>
        <FormAlert>{error}</FormAlert>
        {stage.stage === "password" && (
          <form
            className="grid gap-4"
            noValidate
            onSubmit={(e) => {
              e.preventDefault();
              if (!password) return setError("Enter your password.");
              start.mutate();
            }}
          >
            <FormField label="Password">{(control) => <PasswordInput {...control} value={password} onChange={setPassword} autoComplete="current-password" />}</FormField>
            <DialogFooter>
              <Button type="submit" disabled={start.isPending}>
                {start.isPending ? "Checking…" : "Continue"}
              </Button>
            </DialogFooter>
          </form>
        )}
        {stage.stage === "scan" && (
          <form
            className="grid gap-4"
            noValidate
            onSubmit={(e) => {
              e.preventDefault();
              const problem = codeError(code, false);
              if (problem) return setError(problem);
              enable.mutate();
            }}
          >
            {/* eslint-disable-next-line @next/next/no-img-element -- a data: SVG from the server, allowed by the CSP */}
            <img src={`data:image/svg+xml;utf8,${encodeURIComponent(stage.qr)}`} alt="QR code for your authenticator app" className="mx-auto size-48 rounded-lg bg-white p-2" />
            <div className="grid gap-1">
              <p className="text-xs text-muted-foreground">Can’t scan it? Enter this key in the app:</p>
              <code className="break-all rounded-md bg-muted px-2 py-1.5 font-mono text-sm" data-testid="two-factor-secret">
                {stage.secret}
              </code>
            </div>
            <FormField label="6-digit code">
              {(control) => (
                <Input
                  {...control}
                  inputMode="numeric"
                  autoComplete="one-time-code"
                  maxLength={6}
                  className="font-mono tracking-[0.3em]"
                  value={code}
                  onChange={(e) => setCode(normalizeCode(e.target.value, false))}
                  autoFocus
                />
              )}
            </FormField>
            <DialogFooter>
              <Button type="submit" disabled={enable.isPending}>
                {enable.isPending ? "Checking…" : "Turn on"}
              </Button>
            </DialogFooter>
          </form>
        )}
        {stage.stage === "codes" && (
          <>
            <RecoveryCodes codes={stage.codes} note="Your other sessions were signed out." />
            <DialogFooter>
              <Button type="button" onClick={onDone}>
                I’ve saved them
              </Button>
            </DialogFooter>
          </>
        )}
    </>
  );
}

function PasswordAndCodeDialog({
  mode,
  open,
  onOpenChange,
}: {
  mode: "disable" | "codes";
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-md" data-testid={mode === "disable" ? "two-factor-disable" : "two-factor-codes"}>
        {open && <PasswordAndCodeBody mode={mode} onDone={() => onOpenChange(false)} />}
      </DialogContent>
    </Dialog>
  );
}

function PasswordAndCodeBody({ mode, onDone }: { mode: "disable" | "codes"; onDone: () => void }) {
  const queryClient = useQueryClient();
  const { refetchMe } = useAuth();
  const [password, setPassword] = useState("");
  const [code, setCode] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [codes, setCodes] = useState<string[] | null>(null);
  const run = useMutation({
    mutationFn: async () => {
      if (mode === "disable") {
        await authApi.twoFactorDisable(password, code.trim());
        return null;
      }
      return (await authApi.recoveryCodes(password)).recovery_codes;
    },
    onSuccess: (result) => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.twoFactor });
      if (mode === "disable") {
        refetchMe();
        toast.success("Two-factor sign-in is off");
        onDone();
      } else {
        setCodes(result);
      }
    },
    onError: (e) => setError(isApiError(e) && e.fields.code ? fieldMessage(e, "code", "") : fieldMessage(e, "password", "That didn’t work.")),
  });
  return (
    <>
        <DialogHeader>
          <DialogTitle>{mode === "disable" ? "Turn off two-factor sign-in" : "New recovery codes"}</DialogTitle>
          <DialogDescription>
            {mode === "disable"
              ? "Enter your password and a code from your app (or a recovery code)."
              : codes
                ? "Your old recovery codes no longer work."
                : "Enter your password. New codes replace the old ones."}
          </DialogDescription>
        </DialogHeader>
        <FormAlert>{error}</FormAlert>
        {codes ? (
          <>
            <RecoveryCodes codes={codes} />
            <DialogFooter>
              <Button type="button" onClick={onDone}>
                Done
              </Button>
            </DialogFooter>
          </>
        ) : (
          <form
            className="grid gap-4"
            noValidate
            onSubmit={(e) => {
              e.preventDefault();
              if (!password) return setError("Enter your password.");
              if (mode === "disable" && code.trim().length < 6) return setError("Enter a code from your app or a recovery code.");
              run.mutate();
            }}
          >
            <FormField label="Password">{(control) => <PasswordInput {...control} value={password} onChange={setPassword} autoComplete="current-password" />}</FormField>
            {mode === "disable" && (
              <FormField label="Code">
                {(control) => <Input {...control} autoComplete="one-time-code" autoCapitalize="none" spellCheck={false} value={code} onChange={(e) => setCode(e.target.value)} />}
              </FormField>
            )}
            <DialogFooter>
              <Button type="submit" variant={mode === "disable" ? "destructive" : "default"} disabled={run.isPending}>
                {run.isPending ? "Working…" : mode === "disable" ? "Turn off" : "Create new codes"}
              </Button>
            </DialogFooter>
          </form>
        )}
    </>
  );
}

function TwoFactorSection() {
  const status = useQuery({ queryKey: queryKeys.twoFactor, queryFn: authApi.twoFactor });
  const [setup, setSetup] = useState(false);
  const [dialog, setDialog] = useState<"disable" | "codes" | null>(null);
  if (status.isPending) return <Skeleton className="h-32 rounded-2xl" />;
  if (status.isError) return <ErrorState error={status.error} title="Couldn’t load two-factor sign-in" onRetry={() => void status.refetch()} />;
  const s = status.data;
  if (!s.available) {
    return (
      <SettingsSection title="Two-factor sign-in" description="You sign in through your identity provider, which handles a second factor. Set a password above to use Sonara’s own two-factor sign-in.">
        <p className="text-sm text-muted-foreground">Not available for single sign-on accounts without a password.</p>
      </SettingsSection>
    );
  }
  return (
    <SettingsSection
      title="Two-factor sign-in"
      description="Ask for a code from an authenticator app after your password, so a stolen password alone can’t get in."
      footer={
        s.enabled ? (
          <>
            <Button variant="outline" onClick={() => setDialog("codes")}>
              New recovery codes
            </Button>
            <Button variant="outline" className="text-destructive hover:text-destructive" onClick={() => setDialog("disable")}>
              Turn off
            </Button>
          </>
        ) : (
          <DemoAware feature="account" className="justify-end">
            {(demo) => (
              <Button onClick={() => setSetup(true)} disabled={demo.disabled} aria-describedby={demo["aria-describedby"]} data-testid="two-factor-enable">
                <ShieldCheck aria-hidden /> Turn on
              </Button>
            )}
          </DemoAware>
        )
      }
    >
      <div className="flex flex-wrap items-center gap-2 text-sm" data-testid="two-factor-status">
        {s.enabled ? (
          <>
            <Badge>On</Badge>
            <span className="text-muted-foreground">
              Since {formatDate(s.enabled_at)} · {s.recovery_codes_left} recovery code{s.recovery_codes_left === 1 ? "" : "s"} left
            </span>
          </>
        ) : (
          <>
            <Badge variant="secondary">Off</Badge>
            <span className="text-muted-foreground">Only your password is needed to sign in.</span>
          </>
        )}
      </div>
      <TwoFactorSetupDialog open={setup} onOpenChange={setSetup} />
      <PasswordAndCodeDialog mode={dialog ?? "codes"} open={dialog !== null} onOpenChange={(o) => !o && setDialog(null)} />
    </SettingsSection>
  );
}

// ----- linked accounts -----------------------------------------------------------------------------------

function LinkedNotice() {
  const linked = useSearchParams().get("linked") === "1";
  if (!linked) return null;
  return (
    <p className="flex items-center gap-2 rounded-xl border border-brand/40 bg-brand/5 p-3 text-sm" role="status" data-testid="linked-notice">
      <CheckCircle2 className="size-4 shrink-0 text-brand-text" aria-hidden /> Your identity provider account is now linked. You can sign in with it.
    </p>
  );
}

function LinkedAccounts({ user }: { user: User }) {
  const queryClient = useQueryClient();
  const oidc = useQuery({ queryKey: queryKeys.oidcStatus, queryFn: authApi.oidc, staleTime: 60_000 });
  const identities = useQuery({ queryKey: queryKeys.identities, queryFn: authApi.identities });
  const [removing, setRemoving] = useState<string | null>(null);
  const link = useMutation({
    mutationFn: authApi.oidcLink,
    onSuccess: ({ url }) => {
      window.location.assign(url);
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t start linking.")),
  });
  const items = identities.data?.items ?? [];
  if (!oidc.data?.enabled && items.length === 0) return null;
  return (
    <SettingsSection
      title="Linked accounts"
      description="Sign in to Sonara with an identity provider account linked here."
      footer={
        oidc.data?.enabled ? (
          <DemoAware feature="account" className="justify-end">
            {(demo) => (
              <Button variant="outline" onClick={() => link.mutate()} disabled={link.isPending || demo.disabled} aria-describedby={demo["aria-describedby"]}>
                <Link2 aria-hidden /> Link {oidc.data?.provider_name} account
              </Button>
            )}
          </DemoAware>
        ) : undefined
      }
    >
      <Suspense>
        <LinkedNotice />
      </Suspense>
      {identities.isPending ? (
        <Skeleton className="h-16" />
      ) : identities.isError ? (
        <ErrorState error={identities.error} title="Couldn’t load linked accounts" onRetry={() => void identities.refetch()} />
      ) : items.length === 0 ? (
        <p className="text-sm text-muted-foreground">Nothing linked yet.</p>
      ) : (
        <ul className="grid gap-2">
          {items.map((i) => (
            <li key={i.id} className="flex flex-wrap items-center gap-3 rounded-xl border bg-background/40 p-3">
              <KeyRound className="size-5 shrink-0 text-muted-foreground" aria-hidden />
              <div className="grid min-w-0 flex-1 gap-0.5">
                <span className="truncate text-sm font-medium">{i.email ?? i.provider}</span>
                <span className="truncate text-xs text-muted-foreground">
                  {i.issuer} · linked {formatDate(i.created_at)}
                  {i.last_login_at ? ` · last used ${formatDateTime(i.last_login_at)}` : ""}
                </span>
              </div>
              <Button variant="ghost" size="sm" onClick={() => setRemoving(i.id)}>
                <Unlink aria-hidden /> Unlink
              </Button>
            </li>
          ))}
        </ul>
      )}
      <ConfirmDialog
        open={removing !== null}
        onOpenChange={(o) => !o && setRemoving(null)}
        title="Unlink this account?"
        description="You won’t be able to sign in with it until you link it again."
        confirmLabel="Unlink"
        destructive
        onConfirm={async () => {
          if (!removing) return;
          try {
            await authApi.removeIdentity(removing);
            void queryClient.invalidateQueries({ queryKey: queryKeys.identities });
            toast.success("Account unlinked");
          } catch (error) {
            toast.error(
              isApiError(error) && error.status === 409
                ? user.password_set === false
                  ? "This is the only way into your account. Set a password first, then unlink it."
                  : errorMessage(error, "Couldn’t unlink the account.")
                : errorMessage(error, "Couldn’t unlink the account."),
            );
            throw error;
          }
        }}
      />
    </SettingsSection>
  );
}

/** Settings → Account: password, two-factor sign-in and linked accounts. */
export function AccountSecurityPage() {
  const user = useCurrentUser();
  return (
    <div className="grid min-w-0 gap-6">
      <PageIntro title="Account and security" description="How you sign in to Sonara." />
      <PasswordSection key={String(user.password_set)} user={user} />
      <TwoFactorSection />
      <LinkedAccounts user={user} />
    </div>
  );
}
