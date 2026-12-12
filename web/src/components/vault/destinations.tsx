"use client";

/**
 * Sonara Vault (Phase 40), W1: backup destinations (`/vault/destinations`, vault.manage): each one's health, role and
 * failure domain, encryption, what keeps its data from being deleted (the API's label, never a stronger one), the
 * provider's capabilities and usage; add one on a Storage location (an existing Vault repository under the prefix is
 * adopted), test the connection, change it, and forget it (Sonara's records only: the data stays).
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { HardDrive, Plug, Plus } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { SelectField } from "@/components/ui/fields";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { EmptyState } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";
import { errorMessage, isApiError } from "@/lib/api/errors";
import { storageApi, storageKeys } from "@/lib/storage/api";
import { opsKeys, vaultApi } from "@/lib/vault/api";
import { formatCount } from "@/lib/vault/format";
import { HEALTH_LABELS, healthTone, humanize, label, ROLE_LABELS, SITE_LABELS } from "@/lib/vault/labels";
import type { DeclaredRole, DestinationCreate, DestinationPatch, DestinationTest, Encryption, FailureDomain, VaultDestination } from "@/lib/vault/types";
import { formatBytes, formatDateTime } from "@/lib/utils/format";
import { Badge, Facts, Panel, QueryState, Section, useVaultPermission, VaultPage } from "./shared";

const GB = 1024 ** 3;

/** What the provider said about versioning, Object Lock and lifecycle rules, in its words (nothing added). */
export function capabilityLines(destination: Pick<VaultDestination, "capabilities">): string[] {
  const caps = destination.capabilities ?? {};
  const out: string[] = [];
  if (typeof caps.versioning === "string") out.push(`Versioning: ${humanize(caps.versioning).toLowerCase()}`);
  const lock = caps.object_lock;
  if (lock && typeof lock === "object" && typeof lock.status === "string") {
    const extra = [lock.mode, lock.default_days ? `${lock.default_days} days by default` : null].filter(Boolean).join(", ");
    out.push(`Object Lock: ${humanize(lock.status).toLowerCase()}${extra ? ` (${extra})` : ""}`);
  }
  const lifecycle = caps.lifecycle;
  if (lifecycle && typeof lifecycle === "object" && typeof lifecycle.status === "string") out.push(`Lifecycle rules: ${humanize(lifecycle.status).toLowerCase()}`);
  return out;
}

export function failureDomainText(domain: FailureDomain): string {
  const parts: string[] = [];
  if (domain.site) parts.push(label(SITE_LABELS, domain.site));
  if (domain.hardware_group) parts.push(`hardware: ${domain.hardware_group}`);
  if (domain.provider_account) parts.push(`account: ${domain.provider_account}`);
  if (domain.region) parts.push(`region: ${domain.region}`);
  if (domain.offline) parts.push("kept offline");
  return parts.join(", ") || "Not declared";
}

const STEP_LABELS: Record<string, string> = { connect: "Connect", write: "Write a test file", read: "Read it back", delete: "Delete it", repository: "Check the Vault repository" };

function TestResult({ result }: { result: DestinationTest }) {
  return (
    <div className="grid gap-1 text-sm" role="status" data-testid="destination-test-result">
      <p className={result.ok ? "font-medium" : "font-medium text-destructive"}>{result.ok ? "The connection test passed." : `The connection test failed${result.error ? `: ${result.error}` : "."}`}</p>
      <ul className="grid gap-0.5 text-muted-foreground">
        {result.steps.map((s) => (
          <li key={s.step}>
            {STEP_LABELS[s.step] ?? humanize(s.step)}: {s.ok === null ? "not tried" : s.ok ? `passed${s.ms !== null ? ` (${s.ms} ms)` : ""}` : `failed${s.error ? `: ${s.error}` : ""}`}
          </li>
        ))}
      </ul>
    </div>
  );
}

function DestinationCard({ destination, onEdit, onForget }: { destination: VaultDestination; onEdit: () => void; onForget: () => void }) {
  const queryClient = useQueryClient();
  const [result, setResult] = useState<DestinationTest | null>(null);
  const test = useMutation({
    mutationFn: () => vaultApi.testDestination(destination.id),
    onSuccess: async (answer) => {
      setResult(answer);
      await queryClient.invalidateQueries({ queryKey: opsKeys.destinations });
    },
    onError: (error) => toast.error(errorMessage(error, "The test couldn’t run.")),
  });
  const caps = capabilityLines(destination);
  const where = destination.kind === "builtin" ? "This server’s backup folder" : `${destination.storage_location?.name ?? "A removed storage location"}${destination.prefix ? ` / ${destination.prefix}` : ""}`;
  return (
    <li className="grid gap-3 rounded-2xl border bg-card p-4 text-sm" data-testid="vault-destination">
      <div className="flex flex-wrap items-center gap-2">
        <p className="font-medium">{destination.name}</p>
        <Badge tone={healthTone(destination.health)}>{label(HEALTH_LABELS, destination.health)}</Badge>
        {!destination.enabled && <Badge tone="neutral">Turned off</Badge>}
        <Badge tone={destination.encryption === "none" ? "neutral" : "good"}>{destination.encryption === "none" ? "Not encrypted" : "Encrypted"}</Badge>
      </div>
      <Facts
        items={[
          ["Where", where],
          ["Role", `${destination.role_label}${destination.role_source === "declared" ? " (declared)" : destination.role_source === "detected" ? " (detected)" : ""}`],
          ["Failure domain", failureDomainText(destination.failure_domain)],
          ["Keeps deleted data", destination.immutability.label],
          ["Stored", `${formatBytes(destination.usage.stored_bytes)} in ${formatCount(destination.usage.objects)} objects, ${formatCount(destination.usage.points)} points`],
          ["Quota", destination.quota_bytes ? formatBytes(destination.quota_bytes) : "None"],
          ["Encryption key", destination.key ? `${destination.key.label}${destination.key.status === "retired" ? " (retired)" : ""}` : "None"],
          ["Last checked", destination.last_check_at ? formatDateTime(destination.last_check_at) : "Never"],
        ]}
      />
      <p className="text-muted-foreground">{destination.immutability.detail}</p>
      {destination.role_reasons.length > 0 && <p className="text-muted-foreground">{destination.role_reasons.join(" ")}</p>}
      {destination.role_contradicted && <p className="font-medium">The declared role doesn’t match what Sonara detected. Check the role and failure domain.</p>}
      {caps.length > 0 && <p className="text-muted-foreground">{caps.join(" · ")}</p>}
      {destination.last_error && <p className="text-destructive">Last error: {destination.last_error}</p>}
      {result && <TestResult result={result} />}
      <div className="flex flex-wrap gap-2">
        <Button size="sm" variant="outline" onClick={() => test.mutate()} disabled={test.isPending} data-testid="destination-test">
          <Plug aria-hidden /> {test.isPending ? "Testing…" : "Test connection"}
        </Button>
        <Button size="sm" variant="outline" onClick={onEdit}>
          Change
        </Button>
        {destination.kind !== "builtin" && (
          <Button size="sm" variant="ghost" onClick={onForget}>
            {destination.empty ? "Remove" : "Forget"}
          </Button>
        )}
      </div>
    </li>
  );
}

interface FormState {
  name: string;
  storage_location_id: string;
  prefix: string;
  encryption: Encryption;
  role_declared: DeclaredRole;
  site: "unknown" | "onsite" | "offsite";
  hardware_group: string;
  provider_account: string;
  region: string;
  offline: boolean;
  notes: string;
  immutable_days: number | null;
  quota_gb: number | null;
  enabled: boolean;
}

function initialForm(destination: VaultDestination | null): FormState {
  const d = destination?.failure_domain ?? {};
  return {
    name: destination?.name ?? "",
    storage_location_id: destination?.storage_location?.id ?? "",
    prefix: destination?.prefix ?? "sonara-vault",
    encryption: destination?.encryption ?? "age",
    role_declared: destination?.role_declared ?? "auto",
    site: d.site ?? "unknown",
    hardware_group: d.hardware_group ?? "",
    provider_account: d.provider_account ?? "",
    region: d.region ?? "",
    offline: d.offline ?? false,
    notes: d.notes ?? "",
    immutable_days: destination?.immutable_days ?? null,
    quota_gb: destination?.quota_bytes ? Math.round(destination.quota_bytes / GB) : null,
    enabled: destination?.enabled ?? true,
  };
}

/** The failure domain from the form (empty values left out). */
export function failureDomainBody(form: Pick<FormState, "site" | "hardware_group" | "provider_account" | "region" | "offline" | "notes">): FailureDomain {
  const out: FailureDomain = {};
  if (form.site !== "unknown") out.site = form.site;
  if (form.hardware_group.trim()) out.hardware_group = form.hardware_group.trim();
  if (form.provider_account.trim()) out.provider_account = form.provider_account.trim();
  if (form.region.trim()) out.region = form.region.trim();
  if (form.offline) out.offline = true;
  if (form.notes.trim()) out.notes = form.notes.trim();
  return out;
}

function numberOrNull(value: string): number | null {
  if (value.trim() === "") return null;
  const n = Math.trunc(Number(value));
  return Number.isFinite(n) ? n : null;
}

function DestinationDialog({ destination, onOpenChange }: { destination: VaultDestination | null; onOpenChange: (open: boolean) => void }) {
  const queryClient = useQueryClient();
  const canStorage = useVaultPermission("storage.manage");
  const [form, setForm] = useState<FormState>(() => initialForm(destination));
  const [errors, setErrors] = useState<Record<string, string>>({});
  const set = <K extends keyof FormState>(key: K, value: FormState[K]) => setForm((f) => ({ ...f, [key]: value }));
  const creating = destination === null;
  const builtin = destination?.kind === "builtin";
  const locations = useQuery({ queryKey: storageKeys.locationsBy("general"), queryFn: () => storageApi.locations("general"), enabled: creating && canStorage });
  const keys = useQuery({ queryKey: opsKeys.keys, queryFn: vaultApi.keys });
  const activeKey = keys.data?.items.find((k) => k.status === "active") ?? null;
  const usable = (locations.data?.items ?? []).filter((l) => l.enabled && l.mode === "read_write");
  const save = useMutation({
    mutationFn: async () => {
      const common = {
        name: form.name.trim(),
        encryption: form.encryption,
        quota_bytes: form.quota_gb && form.quota_gb > 0 ? form.quota_gb * GB : null,
        enabled: form.enabled,
        ...(builtin ? {} : { role_declared: form.role_declared, failure_domain: failureDomainBody(form), prefix: form.prefix.trim() }),
      };
      if (creating) {
        const body: DestinationCreate = { ...common, storage_location_id: form.storage_location_id, ...(form.immutable_days ? { immutable_days: form.immutable_days } : {}) };
        return vaultApi.createDestination(body);
      }
      const body: DestinationPatch = { ...common };
      if (form.immutable_days !== (destination.immutable_days ?? null)) body.immutable_days = form.immutable_days;
      return { destination: await vaultApi.updateDestination(destination.id, body), adopted: null };
    },
    onSuccess: async (answer) => {
      const adopted = answer.adopted;
      if (adopted && "found" in adopted && adopted.found > 0) toast.success(`Destination added. An existing Vault repository was found there: ${formatCount(adopted.registered)} recovery points registered.`);
      else if (adopted && "error" in adopted) toast.warning(`Destination added, but its existing backups couldn’t be read: ${adopted.error}`);
      else toast.success(creating ? "Destination added." : "Destination saved.");
      await queryClient.invalidateQueries({ queryKey: opsKeys.destinations });
      onOpenChange(false);
    },
    onError: (error) => {
      if (isApiError(error) && Object.keys(error.fields).length) setErrors(Object.fromEntries(Object.entries(error.fields).map(([k, v]) => [k, v.join(" ")])));
      toast.error(errorMessage(error, "The destination couldn’t be saved."));
    },
  });
  const err = (key: string) => errors[key] ?? null;
  return (
    <Dialog open onOpenChange={(o) => !save.isPending && onOpenChange(o)}>
      <DialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>{creating ? "Add a destination" : `Change ${destination.name}`}</DialogTitle>
          <DialogDescription>
            {creating ? "Backups are stored under a prefix on a Storage location. If Vault backups are already there (from this or another server), they’re found and listed." : "Encryption and the prefix can only change while the destination is empty."}
          </DialogDescription>
        </DialogHeader>
        <FormField label="Name" error={err("name")}>
          {(c) => <Input {...c} value={form.name} maxLength={100} onChange={(e) => set("name", e.target.value)} data-testid="destination-name" />}
        </FormField>
        {creating &&
          (canStorage ? (
            <FormField label="Storage location" error={err("storage_location_id")} hint="General-purpose locations you can write to. Add one in Settings → Storage.">
              {(c) => (
                <SelectField
                  {...c}
                  value={form.storage_location_id}
                  onValueChange={(v) => set("storage_location_id", v)}
                  placeholder={locations.isPending ? "Loading…" : usable.length === 0 ? "No usable locations" : "Choose a location"}
                  options={usable.map((l) => ({ value: l.id, label: `${l.name} (${l.provider.name})` }))}
                />
              )}
            </FormField>
          ) : (
            <p className="text-sm text-muted-foreground">Choosing a Storage location needs the storage.manage permission.</p>
          ))}
        {!builtin && (
          <FormField label="Prefix" error={err("prefix")} hint="The folder on the location that holds the Vault repository.">
            {(c) => <Input {...c} value={form.prefix} maxLength={420} onChange={(e) => set("prefix", e.target.value)} />}
          </FormField>
        )}
        <FormField
          label="Encryption"
          error={err("encryption") ?? err("key_id")}
          hint={
            form.encryption === "age" ? (
              activeKey ? (
                `Encrypted with the key “${activeKey.label}”, the newest active key.${activeKey.recovery_paths.length === 0 ? " Export its recovery kit first: a destination away from this server can’t use a key without a recovery copy." : ""}`
              ) : (
                <>
                  No active key yet. <Link href="/vault/settings#keys" className="underline underline-offset-4">Create one in Vault settings</Link>.
                </>
              )
            ) : (
              "Anyone who can read the location can read these backups."
            )
          }
        >
          {(c) => (
            <SelectField
              {...c}
              value={form.encryption}
              onValueChange={(v) => set("encryption", v)}
              options={[
                { value: "age" as Encryption, label: "Encrypted" },
                { value: "none" as Encryption, label: "Not encrypted" },
              ]}
            />
          )}
        </FormField>
        {!builtin && (
          <>
            <FormField label="Role" error={err("role_declared")} hint="Independent copies survive losing this server; local rollback copies don’t.">
              {(c) => (
                <SelectField
                  {...c}
                  value={form.role_declared}
                  onValueChange={(v) => set("role_declared", v)}
                  options={(["auto", "independent", "local_rollback"] as const).map((v) => ({ value: v, label: label(ROLE_LABELS, v) }))}
                />
              )}
            </FormField>
            <fieldset className="grid gap-3 rounded-lg border p-3">
              <legend className="px-1 text-sm font-medium">Failure domain</legend>
              <p className="text-[0.8rem] text-muted-foreground">What it fails together with. Used to count independent copies for 3-2-1.</p>
              <FormField label="Site" error={err("failure_domain.site")}>
                {(c) => (
                  <SelectField {...c} value={form.site} onValueChange={(v) => set("site", v)} options={(["unknown", "onsite", "offsite"] as const).map((v) => ({ value: v, label: label(SITE_LABELS, v) }))} />
                )}
              </FormField>
              <FormField label="Hardware group" optional error={err("failure_domain.hardware_group")} hint="Destinations with the same group fail together, like two folders on one NAS.">
                {(c) => <Input {...c} value={form.hardware_group} maxLength={100} onChange={(e) => set("hardware_group", e.target.value)} />}
              </FormField>
              <FormField label="Provider account" optional error={err("failure_domain.provider_account")}>
                {(c) => <Input {...c} value={form.provider_account} maxLength={100} onChange={(e) => set("provider_account", e.target.value)} />}
              </FormField>
              <FormField label="Region" optional error={err("failure_domain.region")}>
                {(c) => <Input {...c} value={form.region} maxLength={64} onChange={(e) => set("region", e.target.value)} />}
              </FormField>
              <SwitchRow title="Kept offline" description="Disconnected or rotated media, declared by you." control={(p) => <Switch {...p} checked={form.offline} onCheckedChange={(v) => set("offline", v)} />} />
              <FormField label="Notes" optional error={err("failure_domain.notes")}>
                {(c) => <Textarea {...c} rows={2} value={form.notes} maxLength={500} onChange={(e) => set("notes", e.target.value)} />}
              </FormField>
            </fieldset>
            <FormField label="Lock new objects for … days" optional error={err("immutable_days")} hint="Needs a bucket with S3 Object Lock on. Test the connection first so Sonara can see it.">
              {(c) => <Input {...c} type="number" min={1} max={36500} className="max-w-40" value={form.immutable_days ?? ""} onChange={(e) => set("immutable_days", numberOrNull(e.target.value))} />}
            </FormField>
          </>
        )}
        <FormField label="Quota (GB)" optional error={err("quota_bytes")} hint="Media backups wait when it’s reached.">
          {(c) => <Input {...c} type="number" min={1} className="max-w-40" value={form.quota_gb ?? ""} onChange={(e) => set("quota_gb", numberOrNull(e.target.value))} />}
        </FormField>
        <SwitchRow title="Turned on" control={(p) => <Switch {...p} checked={form.enabled} onCheckedChange={(v) => set("enabled", v)} />} />
        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)} disabled={save.isPending}>
            Cancel
          </Button>
          <Button onClick={() => save.mutate()} disabled={save.isPending || !form.name.trim() || (creating && !form.storage_location_id)} data-testid="destination-save">
            {save.isPending ? "Saving…" : creating ? "Add destination" : "Save"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function DestinationsBody() {
  const queryClient = useQueryClient();
  const query = useQuery({ queryKey: opsKeys.destinations, queryFn: vaultApi.destinations });
  const [editing, setEditing] = useState<VaultDestination | "new" | null>(null);
  const [forgetting, setForgetting] = useState<VaultDestination | null>(null);
  return (
    <Section
      id="destinations"
      title="Destinations"
      description="Where recovery points are stored: this server’s backup folder and Storage locations."
      action={
        <Button onClick={() => setEditing("new")} data-testid="destination-add">
          <Plus aria-hidden /> Add destination
        </Button>
      }
    >
      <QueryState query={query} label="Loading destinations" errorTitle="Couldn’t load the destinations">
        {(data) =>
          data.items.length === 0 ? (
            <EmptyState icon={HardDrive} title="No destinations yet" description="Add a Storage location as a destination to keep copies away from this server." />
          ) : (
            <ul className="grid gap-3">
              {data.items.map((d) => (
                <DestinationCard key={d.id} destination={d} onEdit={() => setEditing(d)} onForget={() => setForgetting(d)} />
              ))}
            </ul>
          )
        }
      </QueryState>
      {editing && <DestinationDialog destination={editing === "new" ? null : editing} onOpenChange={(o) => !o && setEditing(null)} />}
      <ConfirmDialog
        open={forgetting !== null}
        onOpenChange={(o) => !o && setForgetting(null)}
        title={forgetting?.empty ? `Remove “${forgetting?.name ?? ""}”?` : `Forget “${forgetting?.name ?? ""}”?`}
        description={
          forgetting?.empty
            ? "Nothing is stored there yet. The destination is removed from Vault."
            : "Sonara forgets this destination and its copies. Nothing is deleted on the storage: the backups stay there, and adding the same location and prefix again finds them."
        }
        confirmLabel={forgetting?.empty ? "Remove" : "Forget destination"}
        destructive
        onConfirm={async () => {
          if (!forgetting) return;
          try {
            if (forgetting.empty) await vaultApi.deleteDestination(forgetting.id);
            else {
              const answer = await vaultApi.forgetDestination(forgetting.id);
              toast.success(`Forgotten: ${formatCount(answer.removed.copies_forgotten)} copies. The data on the storage is untouched.`);
            }
          } catch (error) {
            toast.error(errorMessage(error, "The destination couldn’t be removed."));
            throw error;
          }
          await queryClient.invalidateQueries({ queryKey: opsKeys.destinations });
        }}
      />
      <Panel className="text-sm text-muted-foreground">
        <p>
          “Keeps deleted data” is what the provider reports. Only provider-enforced locks keep data from someone with the account’s credentials; versioning and Sonara’s own holds don’t.
        </p>
      </Panel>
    </Section>
  );
}

export function DestinationsPage() {
  return (
    <VaultPage permission="vault.manage">
      <DestinationsBody />
    </VaultPage>
  );
}
