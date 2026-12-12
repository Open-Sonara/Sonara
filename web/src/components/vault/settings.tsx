"use client";

/**
 * Sonara Vault (Phase 40), W1: Vault settings (`/vault/settings`, vault.use). Everyone sets their own Vault
 * notifications (threshold and digest; muting the category silences critical ones too). People who manage backups
 * (vault.manage) also get the encryption keys (`#keys`: recovery kit, recovery passphrase, offline keys, rotation),
 * the protection rules for risky operations (`#protection`) and the server's Vault settings (`#server`).
 *
 * The recovery kit, the password re-entered for it and the passphrase never go through React Query: they're sent
 * with a plain call, the kit is handed to the browser as a file, and nothing of them is kept afterwards.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { FileDown, KeyRound, Plus, RotateCw, Trash2 } from "lucide-react";
import Link from "next/link";
import { useState, type FormEvent, type ReactNode } from "react";
import { toast } from "sonner";
import { useHashScroll } from "@/components/settings/service-keys";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { SelectField } from "@/components/ui/fields";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { PasswordInput } from "@/components/ui/password-field";
import { EmptyState } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { timeZones } from "@/lib/rewind/rewind";
import { opsKeys, vaultApi, vaultKeys } from "@/lib/vault/api";
import { saveTextFile } from "@/lib/vault/download";
import { label, OPERATION_KIND_LABELS, PROTECTS_LABELS, REQUIREMENT_HINTS, REQUIREMENT_LABELS, SEVERITY_LABELS } from "@/lib/vault/labels";
import { passphraseRules, SETTING_RANGES, settingsBody, settingsDraft, settingsProblems, type RangedSetting, type SettingsDraft } from "@/lib/vault/settings-form";
import type { Frequency, NotificationPrefs, ProtectionRule, ProtectionRules, Requirement, Severity, VaultKey, VaultSettings } from "@/lib/vault/types";
import { formatDate, formatDateTime } from "@/lib/utils/format";
import { cn } from "@/lib/utils";
import { Badge, Facts, IntInput, JobStatusBadge, Panel, QueryState, Section, useVaultPermission, VaultPage } from "./shared";

const DEFAULT = "default";
const FREQUENCY_LABELS: Record<Frequency, string> = { instant: "At once", daily: "Daily digest", weekly: "Weekly digest" };
const DIGEST_LABELS: Record<VaultSettings["digest_frequency"], string> = { off: "Off (everyone gets them at once)", daily: "Daily digest", weekly: "Weekly digest" };
const SEVERITIES: Severity[] = ["info", "warning", "critical"];
const REQUIREMENTS: Requirement[] = ["required", "best_effort", "off"];

/** The events always sent at once, whatever the threshold or digest (`ALWAYS` in `services/vault/notify.py`). */
const ALWAYS_LABELS: Record<string, string> = {
  "vault.protection_blocked": "An operation blocked by its protection",
  "vault.recovery_objective_violated": "A missed recovery objective",
};

/** What each digest line counts (`LINES` in `services/vault/notify.py`). */
const DIGEST_LINE_LABELS: Record<string, string> = {
  backups_completed: "Backups completed",
  backups_failed: "Backups failed",
  verifications_passed: "Recovery points verified",
  verifications_failed: "Verifications failed",
  restore_tests_passed: "Restore tests passed",
  restore_tests_failed: "Restore tests failed",
  points_expiring: "Recovery points expiring within a week",
  restores_finished: "Your restores that finished",
};

const RECOVERY_PATH_LABELS: Record<string, string> = { kit: "Recovery kit downloaded", passphrase: "Recovery passphrase set", offline: "Offline key added" };

function fieldErrors(error: unknown): Record<string, string> {
  if (!isApiError(error)) return {};
  return Object.fromEntries(Object.entries(error.fields).map(([key, messages]) => [key.replace(/^body\./, ""), messages.join(" ")]));
}

/** Text with `code` spans (the server's offline key hint), shown with the commands as code. */
export function CodeText({ text }: { text: string }) {
  return (
    <>
      {text.split("`").map((part, index) =>
        index % 2 === 1 ? (
          <code key={index} className="rounded bg-muted px-1 py-0.5 font-mono text-[0.8em] break-all">
            {part}
          </code>
        ) : (
          <span key={index}>{part}</span>
        ),
      )}
    </>
  );
}

// --- notifications (everyone) -----------------------------------------------------------------------------------

function Choice<T extends string>({ label: title, hint, value, defaultLabel, options, labels, disabled, onChange, testId }: {
  label: string;
  hint: ReactNode;
  value: T | null;
  defaultLabel: string;
  options: readonly T[];
  labels: Record<T, string>;
  disabled: boolean;
  onChange: (value: T | null) => void;
  testId: string;
}) {
  return (
    <FormField label={title} hint={hint}>
      {(c) => (
        <div data-testid={testId}>
          <SelectField<string>
            {...c}
            value={value ?? DEFAULT}
            disabled={disabled}
            onValueChange={(v) => onChange(v === DEFAULT ? null : (v as T))}
            options={[{ value: DEFAULT, label: defaultLabel }, ...options.map((o) => ({ value: o as string, label: labels[o] }))]}
          />
        </div>
      )}
    </FormField>
  );
}

function NotificationsBody({ prefs, manage }: { prefs: NotificationPrefs; manage: boolean }) {
  const queryClient = useQueryClient();
  const save = useMutation({
    mutationFn: vaultApi.saveNotifications,
    onSuccess: (saved) => {
      queryClient.setQueryData(opsKeys.notifications, saved);
      toast.success("Your Vault notifications are saved.");
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t save your Vault notifications.")),
  });
  return (
    <Panel data-testid="vault-notifications">
      {prefs.muted && (
        <div role="status" className="rounded-xl border border-warning/60 bg-warning/10 p-3 text-sm" data-testid="vault-notifications-muted">
          You’ve muted Vault notifications, so you get none of them, critical ones included. Open alerts still show in the Vault center.{" "}
          <Link href="/settings/notifications" className="font-medium underline underline-offset-4">
            Notification settings
          </Link>
        </div>
      )}
      <div className="grid gap-4 sm:grid-cols-2">
        {prefs.digests_available ? (
          <Choice<Frequency>
            label="How often"
            hint="A digest sums up backups, verifications, restore tests, expiring recovery points and your restores. Anything it doesn’t sum up still arrives at once."
            value={prefs.chosen_frequency}
            defaultLabel={`Server default (${FREQUENCY_LABELS[prefs.default_frequency].toLowerCase()})`}
            options={["instant", "daily", "weekly"]}
            labels={FREQUENCY_LABELS}
            disabled={save.isPending}
            onChange={(frequency) => save.mutate({ frequency })}
            testId="vault-notification-frequency"
          />
        ) : (
          <p className="text-sm text-muted-foreground" data-testid="vault-digests-off">
            Vault notifications arrive at once: digests are off on this server.{manage ? " You can turn them on under Server settings below." : ""}
          </p>
        )}
        <Choice<Severity>
          label="Which ones"
          hint="Vault notifications below this aren’t sent to you. Critical ones always are."
          value={prefs.chosen_min_severity}
          defaultLabel={`Server default (${label(SEVERITY_LABELS, prefs.default_min_severity).toLowerCase()})`}
          options={SEVERITIES}
          labels={SEVERITY_LABELS as Record<Severity, string>}
          disabled={save.isPending}
          onChange={(min_severity) => save.mutate({ min_severity })}
          testId="vault-notification-severity"
        />
      </div>
      <div className="grid gap-1 text-sm">
        <p className="font-medium">Always sent at once</p>
        <ul className="list-disc pl-5 text-muted-foreground">
          <li>Critical notifications, such as a backup that failed for good, a broken backup chain or an unavailable destination</li>
          {prefs.always_sent.map((event) => (
            <li key={event}>{ALWAYS_LABELS[event] ?? event}</li>
          ))}
        </ul>
      </div>
      {prefs.frequency !== "instant" && prefs.digest_lines.length > 0 && (
        <div className="grid gap-1 text-sm">
          <p className="font-medium">Your {prefs.frequency} digest counts</p>
          <ul className="list-disc pl-5 text-muted-foreground">
            {prefs.digest_lines.map((line) => (
              <li key={line.key}>{DIGEST_LINE_LABELS[line.key] ?? line.key}</li>
            ))}
          </ul>
          <p className="text-xs text-muted-foreground">A period with nothing to count sends no digest.</p>
        </div>
      )}
      {prefs.last_digest_at && <p className="text-xs text-muted-foreground">Last digest: {formatDateTime(prefs.last_digest_at)}</p>}
    </Panel>
  );
}

function NotificationsSection({ manage }: { manage: boolean }) {
  const prefs = useQuery({ queryKey: opsKeys.notifications, queryFn: vaultApi.notifications });
  return (
    <Section id="notifications" title="Your Vault notifications" description="Which Vault notifications you get and how often. These choices are yours only.">
      <QueryState query={prefs} label="Loading your Vault notifications" errorTitle="Couldn’t load your Vault notifications" rows={2}>
        {(data) => <NotificationsBody prefs={data} manage={manage} />}
      </QueryState>
    </Section>
  );
}

// --- keys (vault.manage) ----------------------------------------------------------------------------------------

/** Invalidate what a key change shows: the keys, and the alert `key_not_exported` on the overview and health. */
async function keysChanged(queryClient: ReturnType<typeof useQueryClient>) {
  await Promise.all([
    queryClient.invalidateQueries({ queryKey: opsKeys.keys }),
    queryClient.invalidateQueries({ queryKey: vaultKeys.overview }),
    queryClient.invalidateQueries({ queryKey: vaultKeys.health }),
    queryClient.invalidateQueries({ queryKey: vaultKeys.alerts }),
  ]);
}

/**
 * The recovery kit: confirm, re-enter the password, and the kit is saved as a file. A plain call, never a query or a
 * mutation (whose cache would keep the kit or the password); the password is cleared whatever happens.
 */
function KitDialog({ vaultKey, onOpenChange }: { vaultKey: VaultKey; onOpenChange: (open: boolean) => void }) {
  const queryClient = useQueryClient();
  const user = useCurrentUser();
  const needsPassword = user?.password_set !== false;
  const [password, setPassword] = useState("");
  const [confirmed, setConfirmed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (!confirmed || (needsPassword && !password)) return;
    setBusy(true);
    setError(null);
    try {
      const kit = await vaultApi.recoveryKit(vaultKey.key_id, needsPassword ? password : "");
      saveTextFile(kit.filename, kit.kit);
      toast.success(`Recovery kit saved as ${kit.filename}. Keep it somewhere safe, off this server.`);
      await keysChanged(queryClient);
      onOpenChange(false);
    } catch (failure) {
      const fields = fieldErrors(failure);
      if (fields.current_password) setError(needsPassword ? "That password isn’t right." : fields.current_password);
      else toast.error(errorMessage(failure, "The recovery kit couldn’t be made."));
    } finally {
      setPassword("");
      setBusy(false);
    }
  };
  return (
    <Dialog open onOpenChange={(open) => !busy && onOpenChange(open)}>
      <DialogContent className="sm:max-w-lg">
        <form onSubmit={submit} className="grid gap-4" data-testid="kit-dialog">
          <DialogHeader>
            <DialogTitle>Download the recovery kit</DialogTitle>
            <DialogDescription>
              The kit holds the key “{vaultKey.label}” and each destination’s naming key. With it, the backups this key encrypted can be read without this server, with Sonara’s command
              line. Anyone who has the file can read them too, so keep it offline and away from this server. Each download is recorded in the audit log.
            </DialogDescription>
          </DialogHeader>
          {needsPassword && (
            <FormField label="Your password" error={error}>
              {(c) => <PasswordInput {...c} value={password} onChange={setPassword} autoComplete="current-password" />}
            </FormField>
          )}
          {!needsPassword && error && (
            <p className="text-[0.8rem] text-destructive" role="alert">
              {error}
            </p>
          )}
          <label className="flex min-h-6 items-start gap-2 text-sm">
            <Checkbox className="mt-0.5" checked={confirmed} onCheckedChange={(v) => setConfirmed(v === true)} data-testid="kit-confirm" />
            <span>I’ll keep the recovery kit somewhere safe, off this server.</span>
          </label>
          <DialogFooter>
            <Button type="button" variant="outline" disabled={busy} onClick={() => onOpenChange(false)}>
              Cancel
            </Button>
            <Button type="submit" disabled={busy || !confirmed || (needsPassword && !password)} data-testid="kit-download">
              <FileDown aria-hidden />
              {busy ? "Preparing…" : "Download kit"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

/** Set or replace the recovery passphrase. Sent with a plain call and cleared; never stored by the server either. */
function PassphraseDialog({ vaultKey, onOpenChange }: { vaultKey: VaultKey; onOpenChange: (open: boolean) => void }) {
  const queryClient = useQueryClient();
  const user = useCurrentUser();
  const [passphrase, setPassphrase] = useState("");
  const [repeat, setRepeat] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const rules = passphraseRules(passphrase, user?.username);
  const ready = rules.every((r) => r.met) && passphrase === repeat;
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (!ready) return;
    setBusy(true);
    setError(null);
    try {
      await vaultApi.setPassphrase(vaultKey.key_id, passphrase);
      setPassphrase("");
      setRepeat("");
      toast.success("Recovery passphrase set. Keep it somewhere safe: Sonara doesn’t store it.");
      await keysChanged(queryClient);
      onOpenChange(false);
    } catch (failure) {
      const fields = fieldErrors(failure);
      if (fields.passphrase) setError(`The passphrase ${fields.passphrase}.`);
      else toast.error(errorMessage(failure, "The recovery passphrase couldn’t be set."));
    } finally {
      setBusy(false);
    }
  };
  return (
    <Dialog open onOpenChange={(open) => !busy && onOpenChange(open)}>
      <DialogContent className="sm:max-w-lg">
        <form onSubmit={submit} className="grid gap-4" data-testid="passphrase-dialog">
          <DialogHeader>
            <DialogTitle>{vaultKey.passphrase_set_at ? "Replace the recovery passphrase" : "Set a recovery passphrase"}</DialogTitle>
            <DialogDescription>
              Sonara writes the key “{vaultKey.label}”, locked with this passphrase, to every destination that uses it. The passphrase isn’t stored anywhere: if it’s forgotten, that
              copy can’t be opened.
            </DialogDescription>
          </DialogHeader>
          <FormField
            label="Passphrase"
            error={error}
            hint={
              <ul className="grid gap-0.5" aria-label="Passphrase requirements">
                {rules.map((rule) => (
                  <li key={rule.id} className={cn(rule.met && "text-foreground")}>
                    {rule.met ? "✓ " : "· "}
                    {rule.label}
                    <span className="sr-only">{rule.met ? " (met)" : " (not met)"}</span>
                  </li>
                ))}
              </ul>
            }
          >
            {(c) => <PasswordInput {...c} value={passphrase} onChange={setPassphrase} autoComplete="new-password" />}
          </FormField>
          <FormField label="Repeat the passphrase" error={repeat && repeat !== passphrase ? "The passphrases don’t match." : null}>
            {(c) => <PasswordInput {...c} value={repeat} onChange={setRepeat} autoComplete="new-password" />}
          </FormField>
          <DialogFooter>
            <Button type="button" variant="outline" disabled={busy} onClick={() => onOpenChange(false)}>
              Cancel
            </Button>
            <Button type="submit" disabled={busy || !ready} data-testid="passphrase-save">
              {busy ? "Saving…" : "Set passphrase"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

function OfflineKeyDialog({ vaultKey, hint, onOpenChange }: { vaultKey: VaultKey; hint: string; onOpenChange: (open: boolean) => void }) {
  const queryClient = useQueryClient();
  const [recipient, setRecipient] = useState("");
  const [name, setName] = useState("Offline key");
  const [errors, setErrors] = useState<Record<string, string>>({});
  const add = useMutation({
    mutationFn: () => vaultApi.addRecipient(vaultKey.key_id, recipient.trim(), name.trim() || "Offline key"),
    onSuccess: async () => {
      toast.success("Offline key added.");
      await keysChanged(queryClient);
      onOpenChange(false);
    },
    onError: (error) => {
      const fields = fieldErrors(error);
      setErrors(fields);
      if (!Object.keys(fields).length) toast.error(errorMessage(error, "The offline key couldn’t be added."));
    },
  });
  const value = recipient.trim();
  const shapeError = value && (!value.toLowerCase().startsWith("age1") || value.toLowerCase().startsWith("age1pq")) ? "Paste the age1… public key age-keygen printed (not a post-quantum age1pq… key)." : null;
  return (
    <Dialog open onOpenChange={(open) => !add.isPending && onOpenChange(open)}>
      <DialogContent className="sm:max-w-lg">
        <form
          onSubmit={(event) => {
            event.preventDefault();
            if (value && !shapeError) add.mutate();
          }}
          className="grid gap-4"
        >
          <DialogHeader>
            <DialogTitle>Add an offline key</DialogTitle>
            <DialogDescription>
              Sonara writes the key “{vaultKey.label}”, encrypted to your offline key, to every destination that uses it. Only the offline key’s file can open that copy.
            </DialogDescription>
          </DialogHeader>
          <p className="text-sm text-muted-foreground">
            <CodeText text={hint} />
          </p>
          <FormField label="Public key" error={errors.recipient ?? shapeError}>
            {(c) => <Input {...c} value={recipient} maxLength={200} spellCheck={false} autoComplete="off" className="font-mono" placeholder="age1…" onChange={(e) => setRecipient(e.target.value)} data-testid="offline-recipient" />}
          </FormField>
          <FormField label="Name" error={errors.label} hint="So you can tell your offline keys apart.">
            {(c) => <Input {...c} value={name} maxLength={100} onChange={(e) => setName(e.target.value)} />}
          </FormField>
          <DialogFooter>
            <Button type="button" variant="outline" disabled={add.isPending} onClick={() => onOpenChange(false)}>
              Cancel
            </Button>
            <Button type="submit" disabled={add.isPending || !value || Boolean(shapeError)} data-testid="offline-add">
              {add.isPending ? "Adding…" : "Add offline key"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

function NewKeyDialog({ onOpenChange }: { onOpenChange: (open: boolean) => void }) {
  const queryClient = useQueryClient();
  const [name, setName] = useState("Vault key");
  const create = useMutation({
    mutationFn: () => vaultApi.createKey(name.trim() || "Vault key"),
    onSuccess: async () => {
      toast.success("Key created. Give it a recovery copy next: download its kit, set a passphrase or add an offline key.");
      await keysChanged(queryClient);
      onOpenChange(false);
    },
    onError: (error) => toast.error(errorMessage(error, "The key couldn’t be created.")),
  });
  return (
    <Dialog open onOpenChange={(open) => !create.isPending && onOpenChange(open)}>
      <DialogContent className="sm:max-w-md">
        <form
          onSubmit={(event) => {
            event.preventDefault();
            create.mutate();
          }}
          className="grid gap-4"
        >
          <DialogHeader>
            <DialogTitle>New encryption key</DialogTitle>
            <DialogDescription>
              Destinations added from now on use the newest active key. Destinations you already have keep their key until it’s rotated. A new key has no recovery copy until you
              download its kit, set a passphrase or add an offline key.
            </DialogDescription>
          </DialogHeader>
          <FormField label="Name">{(c) => <Input {...c} value={name} maxLength={100} onChange={(e) => setName(e.target.value)} data-testid="key-name" />}</FormField>
          <DialogFooter>
            <Button type="button" variant="outline" disabled={create.isPending} onClick={() => onOpenChange(false)}>
              Cancel
            </Button>
            <Button type="submit" disabled={create.isPending} data-testid="key-create">
              {create.isPending ? "Creating…" : "Create key"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

function RotationStatus({ jobId }: { jobId: string }) {
  const job = useQuery({ queryKey: vaultKeys.job(jobId), queryFn: () => vaultApi.job(jobId) });
  return (
    <div className="grid gap-1 text-sm" data-testid="key-rotation">
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-medium">Rotation</span>
        {job.data ? <JobStatusBadge job={job.data} /> : <span className="text-muted-foreground">{job.isError ? "Couldn’t load its status" : "Loading…"}</span>}
        <Link href="/vault/jobs" className="underline underline-offset-4">
          Active jobs
        </Link>
      </div>
      {job.data?.status === "waiting" && job.data.waiting_for === "key_not_exported" && (
        <p className="text-muted-foreground">
          A destination off this server uses this key, so the rotation waits until the new key has a recovery copy. Download the new key’s kit, set its passphrase or add an offline key
          to it below.
        </p>
      )}
    </div>
  );
}

type KeyDialog = { kind: "kit" | "passphrase" | "offline"; key: VaultKey } | { kind: "new" } | null;

function KeyCard({ vaultKey, onOpen }: { vaultKey: VaultKey; onOpen: (dialog: KeyDialog) => void }) {
  const queryClient = useQueryClient();
  const [removing, setRemoving] = useState<string | null>(null);
  const [rotating, setRotating] = useState(false);
  const active = vaultKey.status === "active";
  const remove = async (recipient: string) => {
    try {
      await vaultApi.removeRecipient(vaultKey.key_id, recipient);
      toast.success("Offline key removed.");
      await keysChanged(queryClient);
    } catch (error) {
      toast.error(errorMessage(error, "The offline key couldn’t be removed."));
      throw error;
    }
  };
  const rotate = async () => {
    try {
      await vaultApi.rotateKey(vaultKey.key_id);
      toast.success("Key rotation started.");
      await Promise.all([keysChanged(queryClient), queryClient.invalidateQueries({ queryKey: vaultKeys.jobs })]);
    } catch (error) {
      toast.error(errorMessage(error, "The rotation couldn’t start."));
      throw error;
    }
  };
  const paths = vaultKey.recovery_paths;
  return (
    <Panel data-testid="vault-key">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="grid min-w-0 gap-0.5">
          <h3 className="font-semibold break-words">{vaultKey.label}</h3>
          <p className="font-mono text-xs text-muted-foreground">{vaultKey.key_id}</p>
        </div>
        <Badge tone={active ? "good" : "neutral"}>{active ? "Active" : "Retired"}</Badge>
      </div>
      {!vaultKey.independent_recovery && (
        <p role="status" className="rounded-xl border border-warning/60 bg-warning/10 p-3 text-sm" data-testid="key-no-recovery">
          This key has no recovery copy. If this server is lost, the backups it encrypted can’t be read by anyone, Sonara included, and destinations off this server can’t use it.
          Download its kit, set a passphrase or add an offline key.
        </p>
      )}
      <Facts
        items={[
          ["Created", formatDate(vaultKey.created_at)],
          ...(vaultKey.retired_at ? ([["Retired", formatDate(vaultKey.retired_at)]] as [ReactNode, ReactNode][]) : []),
          [
            "Recovery copies",
            paths.length ? (
              <ul className="grid gap-0.5" data-testid="key-recovery-paths">
                {paths.map((p) => (
                  <li key={p}>
                    {RECOVERY_PATH_LABELS[p] ?? p}
                    {p === "kit" && vaultKey.kit_exported_at ? ` (${formatDate(vaultKey.kit_exported_at)})` : ""}
                    {p === "passphrase" && vaultKey.passphrase_set_at ? ` (${formatDate(vaultKey.passphrase_set_at)})` : ""}
                  </li>
                ))}
              </ul>
            ) : (
              "None"
            ),
          ],
          [
            "Used by",
            vaultKey.destinations.length ? (
              <Link href="/vault/destinations" className="underline underline-offset-4">
                {vaultKey.destinations.map((d) => d.name).join(", ")}
              </Link>
            ) : (
              "No destination"
            ),
          ],
          ["Public key", <span key="r" className="font-mono text-xs break-all">{vaultKey.recipient}</span>],
        ]}
      />
      {vaultKey.offline_recipients.length > 0 && (
        <div className="grid gap-1.5">
          <p className="text-sm font-medium">Offline keys</p>
          <ul className="grid gap-1.5">
            {vaultKey.offline_recipients.map((r) => (
              <li key={r.recipient} className="flex flex-wrap items-center justify-between gap-2 rounded-xl border p-2 text-sm">
                <span className="grid min-w-0">
                  <span>{r.label || "Offline key"}</span>
                  <span className="font-mono text-xs break-all text-muted-foreground">{r.recipient}</span>
                </span>
                <Button size="sm" variant="ghost" onClick={() => setRemoving(r.recipient)} aria-label={`Remove offline key ${r.label || r.recipient}`}>
                  <Trash2 aria-hidden />
                  Remove
                </Button>
              </li>
            ))}
          </ul>
        </div>
      )}
      {vaultKey.rotation_job_id && <RotationStatus jobId={vaultKey.rotation_job_id} />}
      <div className="flex flex-wrap gap-2">
        <Button size="sm" onClick={() => onOpen({ kind: "kit", key: vaultKey })} data-testid="key-kit">
          <FileDown aria-hidden />
          Download recovery kit
        </Button>
        <Button size="sm" variant="outline" onClick={() => onOpen({ kind: "passphrase", key: vaultKey })} data-testid="key-passphrase">
          {vaultKey.passphrase_set_at ? "Replace passphrase" : "Set passphrase"}
        </Button>
        <Button size="sm" variant="outline" onClick={() => onOpen({ kind: "offline", key: vaultKey })} disabled={vaultKey.offline_recipients.length >= 10} data-testid="key-offline">
          Add offline key
        </Button>
        {active && !vaultKey.rotation_job_id && (
          <Button size="sm" variant="outline" onClick={() => setRotating(true)} data-testid="key-rotate">
            <RotateCw aria-hidden />
            Rotate
          </Button>
        )}
      </div>
      <ConfirmDialog
        open={removing !== null}
        onOpenChange={(open) => !open && setRemoving(null)}
        title="Remove this offline key?"
        description={`Sonara writes the key’s offline copy on its destinations again, without this offline key. ${paths.length === 1 && paths[0] === "offline" && vaultKey.offline_recipients.length === 1 ? "It’s this key’s only recovery copy: without it the key has none, and the alert about it opens again." : ""}`.trim()}
        confirmLabel="Remove"
        destructive
        onConfirm={() => (removing ? remove(removing) : undefined)}
      />
      <ConfirmDialog
        open={rotating}
        onOpenChange={setRotating}
        title={`Rotate “${vaultKey.label}”?`}
        description="A new key encrypts from now on, the destinations switch to it, and this key is retired. Existing backups aren’t re-encrypted: they stay readable with this key, so keep its recovery kit. When a destination off this server uses this key, the rotation waits until the new key has a recovery copy."
        confirmLabel="Rotate"
        onConfirm={rotate}
      />
    </Panel>
  );
}

function KeysSection() {
  const keys = useQuery({ queryKey: opsKeys.keys, queryFn: vaultApi.keys });
  const [dialog, setDialog] = useState<KeyDialog>(null);
  const close = (open: boolean) => !open && setDialog(null);
  return (
    <Section
      id="keys"
      title="Encryption keys"
      description="Backups on encrypted destinations are encrypted with these keys. Keep a recovery copy of every key: if this server is lost, it’s the only way to read them. There is no back door."
      action={
        <Button size="sm" variant="outline" onClick={() => setDialog({ kind: "new" })} data-testid="key-new">
          <Plus aria-hidden />
          New key
        </Button>
      }
    >
      <QueryState query={keys} label="Loading encryption keys" errorTitle="Couldn’t load the encryption keys" rows={2}>
        {(data) =>
          data.items.length === 0 ? (
            <EmptyState icon={KeyRound} title="No encryption keys yet" description="An encrypted destination needs one. Create a key, then give it a recovery copy before you use it." />
          ) : (
            <div className="grid gap-3">
              {data.items.map((k) => (
                <KeyCard key={k.key_id} vaultKey={k} onOpen={setDialog} />
              ))}
              {dialog?.kind === "offline" && <OfflineKeyDialog vaultKey={dialog.key} hint={data.offline_key_hint} onOpenChange={close} />}
            </div>
          )
        }
      </QueryState>
      {dialog?.kind === "kit" && <KitDialog vaultKey={dialog.key} onOpenChange={close} />}
      {dialog?.kind === "passphrase" && <PassphraseDialog vaultKey={dialog.key} onOpenChange={close} />}
      {dialog?.kind === "new" && <NewKeyDialog onOpenChange={close} />}
    </Section>
  );
}

// --- protection rules (vault.manage) ----------------------------------------------------------------------------

function ProtectionRow({ rule, saving, onChange }: { rule: ProtectionRule; saving: boolean; onChange: (value: Requirement | null) => void }) {
  const name = rule.label || label(OPERATION_KIND_LABELS, rule.kind);
  return (
    <li className="grid gap-2 py-3 sm:grid-cols-[minmax(0,1fr)_14rem] sm:items-start" data-testid="protection-rule">
      <div className="grid min-w-0 gap-0.5 text-sm">
        <span className="font-medium">{name}</span>
        <span className="text-muted-foreground">Protects: {label(PROTECTS_LABELS, rule.protects).toLowerCase()}</span>
        <span className="flex flex-wrap items-center gap-1.5">
          In force: <Badge tone={rule.requirement === "required" ? "good" : rule.requirement === "off" ? "neutral" : "warning"}>{label(REQUIREMENT_LABELS, rule.requirement)}</Badge>
          {rule.source === "default" && <span className="text-muted-foreground">(the default)</span>}
        </span>
        {rule.source === "assignment" && (
          <span className="text-muted-foreground">
            Required by{" "}
            {rule.policies.map((p, index) => (
              <span key={p.id}>
                {index > 0 && ", "}
                <Link href={`/vault/policies/${p.id}`} className="underline underline-offset-4">
                  {p.name}
                </Link>
              </span>
            ))}
            . The policy’s assignment wins over the setting here until it’s removed.
          </span>
        )}
      </div>
      {rule.configurable ? (
        <FormField label={<span className="sr-only">Requirement for {name}</span>}>
          {(c) => (
            <SelectField<string>
              {...c}
              value={rule.setting ?? DEFAULT}
              disabled={saving}
              onValueChange={(v) => onChange(v === DEFAULT ? null : (v as Requirement))}
              options={[{ value: DEFAULT, label: `Default (${label(REQUIREMENT_LABELS, rule.default).toLowerCase()})` }, ...REQUIREMENTS.map((r) => ({ value: r, label: label(REQUIREMENT_LABELS, r) }))]}
            />
          )}
        </FormField>
      ) : (
        <p className="text-sm text-muted-foreground">Always recorded only: a workflow’s own recovery point never blocks it.</p>
      )}
    </li>
  );
}

function ProtectionBody({ rules }: { rules: ProtectionRules }) {
  const queryClient = useQueryClient();
  const save = useMutation({
    mutationFn: ({ kind, value }: { kind: string; value: Requirement | null }) => vaultApi.saveProtection({ [kind]: value }),
    onSuccess: async (saved, { kind }) => {
      queryClient.setQueryData(opsKeys.protection, saved);
      toast.success(`Protection saved for ${(saved.items.find((r) => r.kind === kind)?.label ?? label(OPERATION_KIND_LABELS, kind)).toLowerCase()}.`);
      await queryClient.invalidateQueries({ queryKey: opsKeys.settings });
    },
    onError: (error) => toast.error(errorMessage(error, "The protection rule couldn’t be saved.")),
  });
  return (
    <Panel>
      <dl className="grid gap-1 text-sm sm:grid-cols-3">
        {REQUIREMENTS.map((r) => (
          <div key={r}>
            <dt className="font-medium">{label(REQUIREMENT_LABELS, r)}</dt>
            <dd className="text-muted-foreground">{REQUIREMENT_HINTS[r]}</dd>
          </div>
        ))}
      </dl>
      <ul className="divide-y" aria-label="Operation kinds">
        {rules.items.map((rule) => (
          <ProtectionRow key={rule.kind} rule={rule} saving={save.isPending} onChange={(value) => save.mutate({ kind: rule.kind, value })} />
        ))}
      </ul>
    </Panel>
  );
}

function ProtectionSection() {
  const rules = useQuery({ queryKey: opsKeys.protection, queryFn: vaultApi.protection });
  return (
    <Section
      id="protection"
      title="Protection for risky operations"
      description={
        <>
          Before an operation that deletes or rewrites data, Sonara can keep what it changes. A policy assigned to an operation kind as required wins over the choice here. Blocked
          operations and overrides are listed under{" "}
          <Link href="/vault/operations" className="underline underline-offset-4">
            Protected operations
          </Link>
          .
        </>
      }
    >
      <QueryState query={rules} label="Loading protection rules" errorTitle="Couldn’t load the protection rules" rows={6}>
        {(data) => <ProtectionBody rules={data} />}
      </QueryState>
    </Section>
  );
}

// --- server settings (vault.manage) -----------------------------------------------------------------------------

const BUILTIN = "builtin";

function Ranged({ field, title, hint, draft, errors, onChange }: { field: RangedSetting; title: string; hint?: ReactNode; draft: SettingsDraft; errors: Record<string, string>; onChange: (value: number) => void }) {
  const [min, max] = SETTING_RANGES[field];
  return (
    <FormField label={title} hint={hint} error={errors[field] ?? null}>
      {(c) => <IntInput {...c} min={min} max={max} value={draft[field]} onValueChange={onChange} data-testid={`setting-${field}`} />}
    </FormField>
  );
}

function ServerSettingsForm({ settings }: { settings: VaultSettings }) {
  const queryClient = useQueryClient();
  const [draft, setDraft] = useState<SettingsDraft>(() => settingsDraft(settings));
  const [errors, setErrors] = useState<Record<string, string>>({});
  const destinations = useQuery({ queryKey: opsKeys.destinations, queryFn: vaultApi.destinations });
  const zones = timeZones();
  const set = <K extends keyof SettingsDraft>(key: K, value: SettingsDraft[K]) => setDraft((d) => ({ ...d, [key]: value }));
  const save = useMutation({
    // Read the settings again first: the protection rules are saved separately and must not be sent back stale.
    mutationFn: async (next: SettingsDraft) => vaultApi.saveSettings(settingsBody(await vaultApi.settings(), next)),
    onSuccess: async (saved) => {
      queryClient.setQueryData(opsKeys.settings, saved);
      setDraft(settingsDraft(saved));
      setErrors({});
      toast.success("Vault settings saved.");
      await Promise.all([queryClient.invalidateQueries({ queryKey: opsKeys.protection }), queryClient.invalidateQueries({ queryKey: opsKeys.notifications })]);
    },
    onError: (error) => {
      setErrors(fieldErrors(error));
      toast.error(errorMessage(error, "The Vault settings couldn’t be saved."));
    },
  });
  const submit = (event: FormEvent) => {
    event.preventDefault();
    const problems = settingsProblems(draft) as Record<string, string>;
    setErrors(problems);
    if (Object.keys(problems).length) {
      toast.error("Check the highlighted settings.");
      return;
    }
    save.mutate(draft);
  };
  const others = (destinations.data?.items ?? []).filter((d) => d.kind !== "builtin");
  const builtinName = (destinations.data?.items ?? []).find((d) => d.kind === "builtin")?.name;
  const destinationKnown = draft.operation_destination_id === null || others.some((d) => d.id === draft.operation_destination_id);
  const props = { draft, errors };
  return (
    <form onSubmit={submit} className="grid gap-4" noValidate data-testid="vault-server-settings">
      <Panel>
        <h3 className="font-semibold">General</h3>
        <div className="grid gap-4 sm:grid-cols-2">
          <FormField label="Time zone" error={errors.timezone ?? null} hint="Schedules, retention and reports use it when a policy doesn’t name its own.">
            {(c) => (
              <>
                <Input {...c} list="vault-settings-zones" value={draft.timezone} maxLength={64} onChange={(e) => set("timezone", e.target.value)} data-testid="setting-timezone" />
                <datalist id="vault-settings-zones">
                  {zones.map((z) => (
                    <option key={z} value={z} />
                  ))}
                </datalist>
              </>
            )}
          </FormField>
          <Ranged {...props} field="max_concurrent_jobs" title="Vault jobs at once" hint="Backups, verifications and restores beyond this wait their turn." onChange={(v) => set("max_concurrent_jobs", v)} />
        </div>
        <SwitchRow
          title="Weekly backup summary"
          description="Once a week Sonara makes a backup summary report and tells the people who manage backups."
          control={(c) => <Switch {...c} checked={draft.weekly_report} onCheckedChange={(v) => set("weekly_report", v)} />}
        />
      </Panel>
      <Panel>
        <h3 className="font-semibold">Protected operations</h3>
        <div className="grid gap-4 sm:grid-cols-2">
          <FormField label="Where operations keep files" error={errors.operation_destination_id ?? null} hint="Files an operation would delete or replace are copied here first.">
            {(c) => (
              <SelectField<string>
                {...c}
                value={draft.operation_destination_id ?? BUILTIN}
                onValueChange={(v) => set("operation_destination_id", v === BUILTIN ? null : v)}
                options={[
                  { value: BUILTIN, label: builtinName ? `${builtinName} (built in)` : "The built-in destination" },
                  ...others.map((d) => ({ value: d.id, label: d.name })),
                  ...(destinationKnown || !draft.operation_destination_id ? [] : [{ value: draft.operation_destination_id, label: destinations.isPending ? "Loading…" : "A destination that no longer exists" }]),
                ]}
              />
            )}
          </FormField>
          <Ranged {...props} field="operation_points_days" title="Keep operation recovery points (days)" hint="Also the points made before Sonara updates its database, and one-off backups (Back up now without a policy). Pin a point to keep it." onChange={(v) => set("operation_points_days", v)} />
          <Ranged {...props} field="operation_point_max_age_min" title="Reuse a database point up to (minutes old)" hint="An operation reuses a recent database recovery point instead of making a new one." onChange={(v) => set("operation_point_max_age_min", v)} />
        </div>
      </Panel>
      <Panel>
        <h3 className="font-semibold">Recycle bin and revisions</h3>
        <div className="grid gap-4 sm:grid-cols-2">
          <Ranged {...props} field="recycle_bin_days" title="Keep recycle bin entries (days)" onChange={(v) => set("recycle_bin_days", v)} />
          <Ranged {...props} field="revision_days" title="Keep revisions (days)" onChange={(v) => set("revision_days", v)} />
          <Ranged {...props} field="revision_max_per_entity" title="Revisions kept per item" hint="The oldest go first." onChange={(v) => set("revision_max_per_entity", v)} />
          <Ranged {...props} field="revision_window_min" title="One revision per item every (minutes)" hint="Significant changes always get their own revision." onChange={(v) => set("revision_window_min", v)} />
          <Ranged {...props} field="metadata_history_days" title="Keep metadata history (days)" hint="0 keeps it all." onChange={(v) => set("metadata_history_days", v)} />
        </div>
        <SwitchRow
          title="Delete files when bin entries expire"
          description="Off: expired library items stay restorable until someone deletes them for good. On: they’re deleted when they expire, protected first like any permanent delete."
          control={(c) => <Switch {...c} checked={draft.recycle_bin_purge_files} onCheckedChange={(v) => set("recycle_bin_purge_files", v)} data-testid="setting-purge-files" />}
        />
      </Panel>
      <Panel>
        <h3 className="font-semibold">Notification defaults</h3>
        <p className="text-sm text-muted-foreground">For everyone who hasn’t chosen otherwise under Your Vault notifications.</p>
        <div className="grid gap-4 sm:grid-cols-2">
          <FormField label="Which ones" error={errors.notification_min_severity ?? null} hint="Critical ones are always sent.">
            {(c) => (
              <SelectField<Severity> {...c} value={draft.notification_min_severity} onValueChange={(v) => set("notification_min_severity", v)} options={SEVERITIES.map((s) => ({ value: s, label: `${label(SEVERITY_LABELS, s)} and above` }))} />
            )}
          </FormField>
          <FormField label="Digest" error={errors.digest_frequency ?? null} hint="With a digest, routine notifications are summed up instead of sent one by one.">
            {(c) => (
              <SelectField<VaultSettings["digest_frequency"]>
                {...c}
                value={draft.digest_frequency}
                onValueChange={(v) => set("digest_frequency", v)}
                options={(["off", "daily", "weekly"] as const).map((v) => ({ value: v, label: DIGEST_LABELS[v] }))}
              />
            )}
          </FormField>
        </div>
      </Panel>
      <div className="flex flex-wrap gap-2">
        <Button type="submit" disabled={save.isPending} data-testid="settings-save">
          {save.isPending ? "Saving…" : "Save settings"}
        </Button>
        <Button
          type="button"
          variant="outline"
          disabled={save.isPending}
          onClick={() => {
            setDraft(settingsDraft(settings));
            setErrors({});
          }}
        >
          Undo changes
        </Button>
      </div>
    </form>
  );
}

function ServerSettingsSection() {
  const settings = useQuery({ queryKey: opsKeys.settings, queryFn: vaultApi.settings });
  return (
    <Section id="server" title="Server settings" description="How Vault runs on this server. Each change is recorded in the audit log.">
      <QueryState query={settings} label="Loading Vault settings" errorTitle="Couldn’t load the Vault settings" rows={4}>
        {(data) => <ServerSettingsForm settings={data} />}
      </QueryState>
    </Section>
  );
}

/**
 * Whether every section has loaded, so a link to one (`#keys` from alerts and destinations, `#protection` from the
 * Pre-operation Safety profile) lands on it rather than where it was before the sections above it grew. The same
 * queries as the sections (one request each); a person without vault.manage only loads their notifications.
 */
function useSectionsLoaded(manage: boolean): boolean {
  const keys = useQuery({ queryKey: opsKeys.keys, queryFn: vaultApi.keys, enabled: manage });
  const protection = useQuery({ queryKey: opsKeys.protection, queryFn: vaultApi.protection, enabled: manage });
  const settings = useQuery({ queryKey: opsKeys.settings, queryFn: vaultApi.settings, enabled: manage });
  const prefs = useQuery({ queryKey: opsKeys.notifications, queryFn: vaultApi.notifications });
  return !prefs.isPending && (!manage || (!keys.isPending && !protection.isPending && !settings.isPending));
}

export function VaultSettingsPage() {
  const manage = useVaultPermission("vault.manage");
  useHashScroll(useSectionsLoaded(manage));
  return (
    <VaultPage permission="vault.use">
      <div className="grid gap-10" data-testid="vault-settings">
        {manage && <KeysSection />}
        {manage && <ProtectionSection />}
        {manage && <ServerSettingsSection />}
        <NotificationsSection manage={manage} />
        {!manage && <p className="text-sm text-muted-foreground">Encryption keys, protection rules and server settings are for people who manage backups (the vault.manage permission).</p>}
      </div>
    </VaultPage>
  );
}
