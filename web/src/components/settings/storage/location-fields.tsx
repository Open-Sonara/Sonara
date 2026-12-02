"use client";

import { useQuery } from "@tanstack/react-query";
import { ChevronDown, ChevronRight, CornerLeftUp, File, Folder, FolderOpen, ListTree } from "lucide-react";
import Link from "next/link";
import { useId, useState, type ReactNode } from "react";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { NumberInput, SelectField } from "@/components/ui/fields";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { Skeleton } from "@/components/ui/skeleton";
import { EmptyState, ErrorState } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";
import { isApiError } from "@/lib/api/errors";
import { storageApi, storageKeys } from "@/lib/storage/api";
import { linkLifetimeWarning } from "@/lib/storage/protection";
import {
  CACHE_PREFERENCE_LABELS,
  ROUTE_PREFERENCE_LABELS,
  CONTENT_TYPE_LABELS,
  STREAMING_DESCRIPTIONS,
  STREAMING_LABELS,
  TIER_DESCRIPTIONS,
  TIER_LABELS,
} from "@/lib/storage/location-display";
import {
  LOCAL_FLAVORS,
  URL_EXPIRY_MAX,
  URL_EXPIRY_MIN,
  connectionFields,
  normalizePrefix,
  routableContentTypes,
  streamingChoices,
  unroutableNotes,
  type ConnectionDraft,
  type OptionsDraft,
  type S3CredentialKind,
  type WhereDraft,
} from "@/lib/storage/location-form";
import type { Flavor, FlavorField, LocalFlavor, StorageCapability, StorageContentType, StorageKind, StorageTier, StreamingMode } from "@/lib/storage/types";
import { formatBytes, formatDateTime } from "@/lib/utils/format";
import type { FieldErrors } from "@/lib/utils/validation";
import { cn } from "@/lib/utils";
import { DirectoryBrowserDialog } from "../directory-browser-dialog";
import { StorageNotice } from "./storage-parts";

/** Props that keep browsers and password managers away from credential fields. */
const SECRET_INPUT = { autoComplete: "new-password", "data-1p-ignore": true, "data-lpignore": "true", autoCapitalize: "none", autoCorrect: "off", spellCheck: false } as const;
const PLAIN_INPUT = { autoComplete: "off", autoCapitalize: "none", autoCorrect: "off", spellCheck: false } as const;

/** A radio choice laid out as a bordered card (title and description). */
export function ChoiceCards<T extends string>({
  label,
  value,
  onChange,
  options,
  columns = 2,
  showLabel = false,
  testId,
}: {
  label: string;
  /** Show the label above the cards (otherwise it is only the group’s accessible name). */
  showLabel?: boolean;
  value: T;
  onChange: (value: T) => void;
  options: { value: T; title: string; description?: ReactNode; disabled?: boolean }[];
  columns?: 1 | 2 | 3;
  testId?: string;
}) {
  const id = useId();
  const group = (
    <RadioGroup
      value={value}
      onValueChange={(v) => onChange(v as T)}
      aria-label={showLabel ? undefined : label}
      aria-labelledby={showLabel ? `${id}-label` : undefined}
      className={cn("grid gap-2", columns === 2 && "sm:grid-cols-2", columns === 3 && "sm:grid-cols-3")}
      data-testid={testId}
    >
      {options.map((o) => (
        <Label
          key={o.value}
          htmlFor={`${id}-${o.value}`}
          className={cn(
            "flex cursor-pointer items-start gap-3 rounded-xl border p-3 has-[[data-state=checked]]:border-brand has-[[data-state=checked]]:bg-brand/5",
            o.disabled && "cursor-not-allowed opacity-60",
          )}
        >
          <RadioGroupItem id={`${id}-${o.value}`} value={o.value} className="mt-0.5" disabled={o.disabled} />
          <span className="grid min-w-0 gap-0.5">
            <span className="text-sm font-medium">{o.title}</span>
            {o.description && <span className="text-xs font-normal text-muted-foreground">{o.description}</span>}
          </span>
        </Label>
      ))}
    </RadioGroup>
  );
  if (!showLabel) return group;
  return (
    <div className="grid gap-2">
      <p id={`${id}-label`} className="text-sm font-medium">
        {label}
      </p>
      {group}
    </div>
  );
}

/** A collapsed group of less common settings. */
export function AdvancedSection({ title, children, defaultOpen = false, forceOpen = false, testId }: { title: string; children: ReactNode; defaultOpen?: boolean; /** Kept open while a field inside has an error. */ forceOpen?: boolean; testId?: string }) {
  const [openState, setOpen] = useState(defaultOpen);
  const open = openState || forceOpen;
  return (
    <Collapsible open={open} onOpenChange={setOpen} className="grid gap-3 rounded-xl border px-4 py-3" data-testid={testId}>
      <CollapsibleTrigger className="flex items-center gap-1.5 text-left text-sm font-medium outline-none focus-visible:ring-2 focus-visible:ring-ring rounded">
        {open ? <ChevronDown className="size-4" aria-hidden /> : <ChevronRight className="size-4" aria-hidden />}
        {title}
      </CollapsibleTrigger>
      <CollapsibleContent className="grid gap-4 pb-1">{children}</CollapsibleContent>
    </Collapsible>
  );
}

const optionalNumber = (v: number) => (Number.isNaN(v) ? null : v);

// --- connection ---------------------------------------------------------------------------------------------------

/** One field from a flavor's `fields`: text, secret (a password input), number, switch or list. */
function FlavorFieldInput({ field, value, onChange, error }: { field: FlavorField; value: string | boolean | undefined; onChange: (value: string | boolean) => void; error?: string }) {
  if (field.type === "boolean") {
    return (
      <div className="rounded-xl border px-4">
        <SwitchRow title={field.label} description={field.help ?? undefined} control={(p) => <Switch {...p} checked={value === true} onCheckedChange={onChange} />} />
      </div>
    );
  }
  return (
    <FormField label={field.label} optional={!field.required} error={error} hint={field.help ?? undefined}>
      {(c) =>
        field.type === "select" && field.options?.length ? (
          <SelectField
            {...c}
            value={typeof value === "string" && value ? value : (field.options[0]?.value ?? "")}
            onValueChange={onChange}
            options={field.options.map((o) => ({ value: o.value, label: o.label }))}
          />
        ) : field.type === "secret" ? (
          <Input {...c} {...SECRET_INPUT} type="password" className="font-mono" value={typeof value === "string" ? value : ""} onChange={(e) => onChange(e.target.value)} placeholder={field.placeholder ?? undefined} />
        ) : (
          <Input
            {...c}
            {...PLAIN_INPUT}
            inputMode={field.type === "number" ? "decimal" : undefined}
            className={cn(field.key.includes("url") || field.key.includes("endpoint") ? "font-mono" : undefined)}
            value={typeof value === "string" ? value : ""}
            onChange={(e) => onChange(e.target.value)}
            placeholder={field.placeholder ?? undefined}
          />
        )
      }
    </FormField>
  );
}

/** The provider part of the wizard: its name, the flavor's connection fields, credentials and the advanced settings. */
export function ConnectionForm({
  kind,
  flavor,
  draft,
  onChange,
  errors,
}: {
  kind: StorageKind;
  flavor: Flavor | undefined;
  draft: ConnectionDraft;
  onChange: (updater: (d: ConnectionDraft) => ConnectionDraft) => void;
  errors: FieldErrors;
}) {
  if (kind === "local") {
    return (
      <div className="grid gap-4">
        <ChoiceCards<LocalFlavor>
          label="Kind of folder"
          value={draft.localFlavor}
          onChange={(localFlavor) => onChange((d) => ({ ...d, localFlavor }))}
          options={LOCAL_FLAVORS.map((f) => ({ value: f.value, title: f.label, description: f.description }))}
          columns={3}
          testId="local-flavor"
        />
        <StorageNotice tone="info">
          Sonara reads shares the way it reads any folder, so mount them into the Sonara containers first (for example as a Docker volume) and add the mount point to{" "}
          <code className="font-mono text-xs">SONARA_STORAGE_LOCAL_BASES</code> unless it’s inside a library base. For SMB and NFS shares Sonara uses timeouts, so a share that
          stops answering can’t hang playback, and it doesn’t rely on change notifications.
        </StorageNotice>
      </div>
    );
  }
  const fields = connectionFields(flavor);
  const set = (key: string, value: string | boolean) => onChange((d) => ({ ...d, values: { ...d.values, [key]: value } }));
  return (
    <div className="grid gap-4">
      {flavor?.notes && flavor.notes.length > 0 && (
        <StorageNotice tone="info" testId="flavor-notes">
          <ul className="grid gap-1">
            {flavor.notes.map((n) => (
              <li key={n}>{n}</li>
            ))}
          </ul>
        </StorageNotice>
      )}
      <FormField label="Provider name" error={errors.providerName} hint="How this account is listed in Sonara. Several locations can use one provider.">
        {(c) => <Input {...c} {...PLAIN_INPUT} value={draft.providerName} onChange={(e) => onChange((d) => ({ ...d, providerName: e.target.value }))} maxLength={100} />}
      </FormField>
      {fields.length > 0 && (
        <div className="grid gap-4 sm:grid-cols-2">
          {fields.map((field) => (
            <div key={field.key} className={cn(field.type === "boolean" || field.key === "endpoint_url" ? "sm:col-span-2" : undefined)}>
              <FlavorFieldInput field={field} value={draft.values[field.key]} onChange={(v) => set(field.key, v)} error={errors[field.key]} />
            </div>
          ))}
        </div>
      )}
      {kind === "s3" && <S3CredentialFields draft={draft} onChange={onChange} errors={errors} />}
      {kind === "module" && fields.some((f) => f.type === "secret") && (
        <p className="text-xs text-muted-foreground">Secret fields are stored encrypted on the server and never shown again.</p>
      )}
      <AdvancedConnection draft={draft} onChange={onChange} errors={errors} />
    </div>
  );
}

/** Access key and secret, environment variable names, or secret files. */
export function S3CredentialFields({
  draft,
  onChange,
  errors,
}: {
  draft: Pick<ConnectionDraft, "credentialKind" | "accessKeyId" | "secretAccessKey" | "sessionToken" | "accessKeyEnv" | "secretEnv" | "accessKeyFile" | "secretFile">;
  onChange: (updater: (d: ConnectionDraft) => ConnectionDraft) => void;
  errors: FieldErrors;
}) {
  const set = <K extends keyof ConnectionDraft>(key: K, value: ConnectionDraft[K]) => onChange((d) => ({ ...d, [key]: value }));
  return (
    <fieldset className="grid gap-3 rounded-xl border p-4" data-testid="credential-fields">
      <legend className="px-1 text-sm font-medium">Credentials</legend>
      <ChoiceCards<S3CredentialKind>
        label="How Sonara gets the keys"
        value={draft.credentialKind}
        onChange={(credentialKind) => set("credentialKind", credentialKind)}
        columns={3}
        options={[
          { value: "static", title: "Access key and secret", description: "Stored encrypted on this server." },
          { value: "env", title: "Environment variables", description: "Read from the server’s environment when used." },
          { value: "file", title: "Secret files", description: "Docker or Kubernetes secrets, read when used." },
        ]}
      />
      {draft.credentialKind === "static" && (
        <div className="grid gap-4 sm:grid-cols-2">
          <FormField label="Access key ID" error={errors.accessKeyId}>
            {(c) => <Input {...c} {...PLAIN_INPUT} className="font-mono" value={draft.accessKeyId} onChange={(e) => set("accessKeyId", e.target.value)} />}
          </FormField>
          <FormField label="Secret access key" error={errors.secretAccessKey}>
            {(c) => <Input {...c} {...SECRET_INPUT} type="password" className="font-mono" value={draft.secretAccessKey} onChange={(e) => set("secretAccessKey", e.target.value)} />}
          </FormField>
          <FormField label="Session token" optional className="sm:col-span-2" hint="Only for temporary credentials.">
            {(c) => <Input {...c} {...SECRET_INPUT} type="password" className="font-mono" value={draft.sessionToken} onChange={(e) => set("sessionToken", e.target.value)} />}
          </FormField>
          <p className="text-xs text-muted-foreground sm:col-span-2">
            Use keys limited to this bucket where the provider allows it. Sonara stores them encrypted and never shows them again; only the last characters of the access key ID are shown.
          </p>
        </div>
      )}
      {draft.credentialKind === "env" && (
        <div className="grid gap-4 sm:grid-cols-2">
          <FormField label="Access key ID variable" error={errors.accessKeyEnv}>
            {(c) => <Input {...c} {...PLAIN_INPUT} className="font-mono" value={draft.accessKeyEnv} onChange={(e) => set("accessKeyEnv", e.target.value)} placeholder="SONARA_S3_ACCESS_KEY" />}
          </FormField>
          <FormField label="Secret access key variable" error={errors.secretEnv}>
            {(c) => <Input {...c} {...PLAIN_INPUT} className="font-mono" value={draft.secretEnv} onChange={(e) => set("secretEnv", e.target.value)} placeholder="SONARA_S3_SECRET_KEY" />}
          </FormField>
          <p className="text-xs text-muted-foreground sm:col-span-2">Set these on the api and worker containers. Sonara stores only the names.</p>
        </div>
      )}
      {draft.credentialKind === "file" && (
        <div className="grid gap-4 sm:grid-cols-2">
          <FormField label="Access key ID file" error={errors.accessKeyFile}>
            {(c) => <Input {...c} {...PLAIN_INPUT} className="font-mono" value={draft.accessKeyFile} onChange={(e) => set("accessKeyFile", e.target.value)} placeholder="/run/secrets/s3_access_key" />}
          </FormField>
          <FormField label="Secret access key file" error={errors.secretFile}>
            {(c) => <Input {...c} {...PLAIN_INPUT} className="font-mono" value={draft.secretFile} onChange={(e) => set("secretFile", e.target.value)} placeholder="/run/secrets/s3_secret_key" />}
          </FormField>
          <p className="text-xs text-muted-foreground sm:col-span-2">
            Files under /run/secrets or the config folder, or allowed by <code className="font-mono">SONARA_STORAGE_SECRET_PATHS</code>. Sonara stores only the paths.
          </p>
        </div>
      )}
    </fieldset>
  );
}

/** Custom CA, timeouts, retries and private-network access. */
export function AdvancedConnection({
  draft,
  onChange,
  errors,
}: {
  draft: Pick<ConnectionDraft, "caCertificate" | "connectTimeoutS" | "readTimeoutS" | "maxAttempts" | "allowPrivateNetwork">;
  onChange: (updater: (d: ConnectionDraft) => ConnectionDraft) => void;
  errors: FieldErrors;
}) {
  const set = <K extends keyof ConnectionDraft>(key: K, value: ConnectionDraft[K]) => onChange((d) => ({ ...d, [key]: value }));
  return (
    <AdvancedSection
      title="Advanced: certificate, timeouts and private networks"
      testId="advanced-connection"
      forceOpen={Boolean(errors.caCertificate || errors.connectTimeoutS || errors.readTimeoutS || errors.maxAttempts)}
    >
      <SwitchRow
        className="pt-0"
        title="Provider on my private network"
        description="For a MinIO or Garage server on your local network, which may also use plain http. It works only while “Allow private network endpoints” is on in the storage settings. Loopback addresses are always refused."
        control={(p) => <Switch {...p} checked={draft.allowPrivateNetwork} onCheckedChange={(v) => set("allowPrivateNetwork", v)} />}
      />
      <FormField label="Custom CA certificate" optional error={errors.caCertificate} hint="For a server whose certificate comes from your own certificate authority. Sonara always verifies certificates; it never turns verification off.">
        {(c) => <Textarea {...c} {...PLAIN_INPUT} className="min-h-24 font-mono text-xs" value={draft.caCertificate} onChange={(e) => set("caCertificate", e.target.value)} placeholder="-----BEGIN CERTIFICATE-----" />}
      </FormField>
      <div className="grid gap-4 sm:grid-cols-3">
        <FormField label="Connect timeout" error={errors.connectTimeoutS}>
          {(c) => <NumberInput {...c} value={draft.connectTimeoutS} onValueChange={(v) => set("connectTimeoutS", v)} suffix="s" />}
        </FormField>
        <FormField label="Read timeout" error={errors.readTimeoutS}>
          {(c) => <NumberInput {...c} value={draft.readTimeoutS} onValueChange={(v) => set("readTimeoutS", v)} suffix="s" />}
        </FormField>
        <FormField label="Attempts" error={errors.maxAttempts} hint="Including the first try.">
          {(c) => <NumberInput {...c} value={draft.maxAttempts} onValueChange={(v) => set("maxAttempts", v)} />}
        </FormField>
      </div>
    </AdvancedSection>
  );
}

// --- where --------------------------------------------------------------------------------------------------------

/** Lists a saved provider's buckets to choose from, when the provider allows listing them. */
function BucketPicker({ providerId, onPick }: { providerId: string; onPick: (bucket: string) => void }) {
  const [open, setOpen] = useState(false);
  const buckets = useQuery({ queryKey: ["storage", "providers", providerId, "buckets"], queryFn: () => storageApi.buckets(providerId), enabled: open, retry: false, staleTime: 30_000 });
  const notSupported = isApiError(buckets.error) && (buckets.error.status === 409 || buckets.error.code === "not_supported");
  return (
    <>
      <Button type="button" variant="outline" onClick={() => setOpen(true)}>
        <ListTree aria-hidden /> Choose
      </Button>
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent className="sm:max-w-md">
          <DialogHeader>
            <DialogTitle>Choose a bucket</DialogTitle>
            <DialogDescription>The buckets these credentials can see.</DialogDescription>
          </DialogHeader>
          {buckets.isPending ? (
            <Skeleton className="h-32" />
          ) : notSupported ? (
            <p className="text-sm text-muted-foreground" data-testid="buckets-not-supported">
              This provider doesn’t list buckets for these credentials (keys limited to one bucket often can’t). Type the bucket name instead.
            </p>
          ) : buckets.isError ? (
            <ErrorState error={buckets.error} title="Couldn’t list the buckets" onRetry={() => void buckets.refetch()} />
          ) : buckets.data.items.length === 0 ? (
            <EmptyState title="No buckets" description="Create a bucket at the provider first, then type its name." />
          ) : (
            <ul className="scrollbar-thin grid max-h-72 gap-0.5 overflow-y-auto" aria-label="Buckets">
              {buckets.data.items.map((b) => (
                <li key={b.name}>
                  <button
                    type="button"
                    className="flex w-full min-w-0 items-center justify-between gap-3 rounded-lg px-2.5 py-2 text-left text-sm outline-none hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring"
                    onClick={() => {
                      onPick(b.name);
                      setOpen(false);
                    }}
                  >
                    <span className="min-w-0 truncate font-mono">{b.name}</span>
                    {b.created_at && <span className="shrink-0 text-xs text-muted-foreground">{formatDateTime(b.created_at)}</span>}
                  </button>
                </li>
              ))}
            </ul>
          )}
          <DialogFooter>
            <Button type="button" variant="outline" onClick={() => setOpen(false)}>
              Close
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}

/** Browses a saved location's folders and files (delimiter listing) to pick an existing prefix. */
export function PrefixBrowserDialog({ open, onOpenChange, locationId, initialPrefix, onSelect }: { open: boolean; onOpenChange: (open: boolean) => void; locationId: string; initialPrefix: string; onSelect: (prefix: string) => void }) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-lg">{open && <PrefixBrowser locationId={locationId} initialPrefix={initialPrefix} onSelect={onSelect} onClose={() => onOpenChange(false)} />}</DialogContent>
    </Dialog>
  );
}

function PrefixBrowser({ locationId, initialPrefix, onSelect, onClose }: { locationId: string; initialPrefix: string; onSelect: (prefix: string) => void; onClose: () => void }) {
  const [prefix, setPrefix] = useState(normalizePrefix(initialPrefix));
  const [cursor, setCursor] = useState<string | null>(null);
  const page = useQuery({ queryKey: [...storageKeys.browse(locationId, prefix), cursor ?? ""], queryFn: () => storageApi.browse(locationId, prefix, cursor), retry: false });
  const parts = prefix.split("/").filter(Boolean);
  const go = (next: string) => {
    setPrefix(next);
    setCursor(null);
  };
  return (
    <>
      <DialogHeader>
        <DialogTitle>Choose a folder</DialogTitle>
        <DialogDescription>Folders and files in this location. Choose the folder that holds your music; Sonara reads everything under it.</DialogDescription>
      </DialogHeader>
      <div className="flex min-w-0 items-center gap-2">
        <Button type="button" variant="outline" size="icon-sm" aria-label="Up one level" disabled={parts.length === 0} onClick={() => go(parts.length > 1 ? `${parts.slice(0, -1).join("/")}/` : "")}>
          <CornerLeftUp aria-hidden />
        </Button>
        <p className="min-w-0 flex-1 truncate font-mono text-xs text-muted-foreground" aria-live="polite">
          {prefix ? `/${prefix}` : "Top level"}
        </p>
      </div>
      <div className="scrollbar-thin -mx-1 max-h-72 min-h-40 overflow-y-auto px-1">
        {page.isPending ? (
          <Skeleton className="h-32" />
        ) : page.isError ? (
          <ErrorState error={page.error} title="Couldn’t list this folder" onRetry={() => void page.refetch()} />
        ) : page.data.prefixes.length === 0 && page.data.objects.length === 0 ? (
          <EmptyState icon={Folder} title="Nothing here" description="This folder is empty." />
        ) : (
          <ul className="grid gap-0.5" aria-label="Folders and files">
            {page.data.prefixes.map((p) => {
              const name = p.slice(prefix.length).replace(/\/$/, "") || p;
              return (
                <li key={p}>
                  <button
                    type="button"
                    onClick={() => go(normalizePrefix(p))}
                    className="flex w-full items-center gap-3 rounded-lg px-2.5 py-2 text-left text-sm outline-none hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring"
                  >
                    <Folder className="size-4 shrink-0 text-muted-foreground" aria-hidden />
                    <span className="min-w-0 flex-1 truncate">{name}</span>
                  </button>
                </li>
              );
            })}
            {page.data.objects.map((o) => (
              <li key={o.key} className="flex items-center gap-3 px-2.5 py-1.5 text-sm text-muted-foreground">
                <File className="size-4 shrink-0" aria-hidden />
                <span className="min-w-0 flex-1 truncate">{o.key.split("/").pop()}</span>
                <span className="shrink-0 text-xs tabular-nums">{formatBytes(o.size)}</span>
              </li>
            ))}
          </ul>
        )}
        {page.data?.cursor && (
          <Button type="button" variant="ghost" size="sm" className="mt-2" onClick={() => setCursor(page.data.cursor)}>
            Show more
          </Button>
        )}
      </div>
      <DialogFooter>
        <Button type="button" variant="outline" onClick={onClose}>
          Cancel
        </Button>
        <Button
          type="button"
          onClick={() => {
            onSelect(prefix);
            onClose();
          }}
        >
          Use {prefix ? "this folder" : "the top level"}
        </Button>
      </DialogFooter>
    </>
  );
}

/** Name, bucket and prefix (or the folder on this server), purpose and mode. */
export function WhereForm({
  kind,
  where,
  onChange,
  errors,
  providerId,
  locationId,
  lockPlace,
  showPurpose = true,
  accessNote,
}: {
  kind: StorageKind;
  where: WhereDraft;
  onChange: (updater: (w: WhereDraft) => WhereDraft) => void;
  errors: FieldErrors;
  /** A saved provider: its buckets can be listed. */
  providerId?: string | null;
  /** A saved location: its folders can be browsed. */
  locationId?: string | null;
  /** Bucket, prefix and folder can't change (the location backs a library folder). */
  lockPlace?: string | null;
  showPurpose?: boolean;
  /** Shown instead of the access choice when something else decides it (a library folder’s read-only setting). */
  accessNote?: string | null;
}) {
  const [browsing, setBrowsing] = useState(false);
  const set = <K extends keyof WhereDraft>(key: K, value: WhereDraft[K]) => onChange((w) => ({ ...w, [key]: value }));
  const locked = Boolean(lockPlace);
  return (
    <div className="grid gap-4">
      <FormField label="Location name" error={errors.name} hint="Shown in track details, rules and reports.">
        {(c) => <Input {...c} {...PLAIN_INPUT} value={where.name} onChange={(e) => set("name", e.target.value)} maxLength={100} placeholder={kind === "local" ? "Music on the NAS" : "Music on R2"} />}
      </FormField>
      {locked && <StorageNotice tone="info">{lockPlace}</StorageNotice>}
      {kind === "s3" && (
        <FormField label="Bucket" error={errors.bucket}>
          {(c) => (
            <div className="flex min-w-0 gap-2">
              <Input {...c} {...PLAIN_INPUT} className="font-mono" value={where.bucket} onChange={(e) => set("bucket", e.target.value)} placeholder="my-music" disabled={locked} />
              {providerId && !locked && <BucketPicker providerId={providerId} onPick={(b) => set("bucket", b)} />}
            </div>
          )}
        </FormField>
      )}
      {kind === "local" ? (
        <FormField
          label="Folder"
          error={errors.basePath}
          hint="A library base, Sonara’s data folder, or a folder under SONARA_STORAGE_LOCAL_BASES (for mounted shares)."
        >
          {(c) => (
            <div className="flex min-w-0 gap-2">
              <Input {...c} {...PLAIN_INPUT} className="font-mono" value={where.basePath} onChange={(e) => set("basePath", e.target.value)} placeholder="/data/nas-music" disabled={locked} />
              {!locked && (
                <Button type="button" variant="outline" onClick={() => setBrowsing(true)}>
                  <FolderOpen aria-hidden /> Browse
                </Button>
              )}
            </div>
          )}
        </FormField>
      ) : (
        <FormField
          label="Prefix"
          optional
          error={errors.prefix}
          hint={
            <>
              A folder inside the {kind === "s3" ? "bucket" : "storage"}, such as <span className="font-mono">music/</span>. Leave it empty to use everything.
              {!locationId && !locked && " You can browse for an existing folder from the location’s settings once it’s saved."}
            </>
          }
        >
          {(c) => (
            <div className="flex min-w-0 gap-2">
              <Input {...c} {...PLAIN_INPUT} className="font-mono" value={where.prefix} onChange={(e) => set("prefix", e.target.value)} onBlur={() => set("prefix", normalizePrefix(where.prefix))} placeholder="music/" disabled={locked} />
              {locationId && !locked && (
                <Button type="button" variant="outline" onClick={() => setBrowsing(true)}>
                  <FolderOpen aria-hidden /> Browse
                </Button>
              )}
            </div>
          )}
        </FormField>
      )}
      {showPurpose && kind !== "local" && (
        <ChoiceCards
          label="What it’s for"
          showLabel
          value={where.purpose}
          onChange={(purpose) => onChange((w) => ({ ...w, purpose, mode: purpose === "general" ? "read_write" : w.mode }))}
          options={[
            { value: "library", title: "Music library", description: "Sonara indexes and plays the music here. After saving, enable it and add it as a music library." },
            { value: "general", title: "Storage for backups, artwork, archives and copies", description: "Sonara writes files here; it isn’t scanned for music." },
          ]}
        />
      )}
      {showPurpose && kind === "local" && (
        <p className="text-sm text-muted-foreground" data-testid="local-purpose-note">
          A folder location on this server holds backups, artwork, archives and copies. To play music from a folder here, add it in{" "}
          <Link href="/settings/library" className="underline underline-offset-2">
            Settings → Library folders
          </Link>
          .
        </p>
      )}
      {accessNote ? (
        <p className="text-sm text-muted-foreground" data-testid="access-note">
          {accessNote}
        </p>
      ) : (
        <ChoiceCards
          label="Access"
          showLabel
          value={where.mode}
          onChange={(mode) => set("mode", mode)}
          options={[
            { value: "read_only", title: "Read-only", description: "Sonara never writes, moves or deletes anything here." },
            { value: "read_write", title: "Read and write", description: "Sonara may add files here (imports, copies, backups). It deletes files only when you ask it to." },
          ]}
        />
      )}
      {kind === "local" ? (
        <DirectoryBrowserDialog
          open={browsing}
          onOpenChange={setBrowsing}
          title="Choose the folder"
          initialPath={where.basePath || null}
          requireWritable={where.mode === "read_write"}
          onSelect={(path) => set("basePath", path)}
        />
      ) : (
        locationId && <PrefixBrowserDialog open={browsing} onOpenChange={setBrowsing} locationId={locationId} initialPrefix={where.prefix} onSelect={(p) => set("prefix", p)} />
      )}
    </div>
  );
}

// --- options ------------------------------------------------------------------------------------------------------

/** Tier, priority, quota, content types, streaming, storage class, limits, cache and estimated costs. */
export function OptionsForm({
  kind,
  flavor,
  capabilities,
  options,
  onChange,
  errors,
  sections = ["placement", "content", "streaming", "limits", "costs"],
  gateway,
}: {
  kind: StorageKind;
  flavor: Flavor | undefined;
  capabilities: Partial<Record<StorageCapability, boolean>> | readonly string[] | null;
  options: OptionsDraft;
  onChange: (updater: (o: OptionsDraft) => OptionsDraft) => void;
  errors: FieldErrors;
  sections?: ("placement" | "content" | "streaming" | "limits" | "costs")[];
  /** An existing location's Streaming tab: offer the cloud gateway (available once it's set up). */
  gateway?: { configured: boolean };
}) {
  const set = <K extends keyof OptionsDraft>(key: K, value: OptionsDraft[K]) => onChange((o) => ({ ...o, [key]: value }));
  const setPricing = <K extends keyof OptionsDraft["pricing"]>(key: K, value: OptionsDraft["pricing"][K]) => onChange((o) => ({ ...o, pricing: { ...o.pricing, [key]: value } }));
  const setThreshold = <K extends keyof OptionsDraft["thresholds"]>(key: K, value: OptionsDraft["thresholds"][K]) => onChange((o) => ({ ...o, thresholds: { ...o.thresholds, [key]: value } }));
  const types = routableContentTypes(kind);
  const choices = streamingChoices(kind, capabilities as never, gateway);
  const classes = flavor?.storage_classes ?? [];
  const show = new Set(sections);
  return (
    <div className="grid gap-5">
      {show.has("placement") && (
        <fieldset className="grid gap-4">
          <legend className="pb-1 text-sm font-semibold">Placement</legend>
          <div className="grid gap-4 sm:grid-cols-3">
            <FormField label="Tier" hint={TIER_DESCRIPTIONS[options.tier]}>
              {(c) => (
                <SelectField<StorageTier>
                  {...c}
                  value={options.tier}
                  onValueChange={(tier) => set("tier", tier)}
                  options={(Object.keys(TIER_LABELS) as StorageTier[]).map((t) => ({ value: t, label: TIER_LABELS[t] }))}
                />
              )}
            </FormField>
            <FormField label="Priority" error={errors.priority} hint="Lower numbers are preferred when several locations fit.">
              {(c) => <NumberInput {...c} value={options.priority} onValueChange={(v) => set("priority", v)} />}
            </FormField>
            <FormField label="Quota" optional error={errors.quotaGb} hint="Sonara stops placing files here above it.">
              {(c) => <NumberInput {...c} value={options.quotaGb} onValueChange={(v) => set("quotaGb", optionalNumber(v))} suffix="GB" />}
            </FormField>
          </div>
          {kind === "s3" &&
            (classes.length > 0 ? (
              <FormField label="Storage class for new files" hint="Classes marked “needs a restore” can’t be played until a restore finishes.">
                {(c) => (
                  <SelectField
                    {...c}
                    value={options.storageClass ?? "__default"}
                    onValueChange={(v) => set("storageClass", v === "__default" ? null : v)}
                    options={[
                      { value: "__default", label: "The provider’s default" },
                      ...classes.map((s) => ({
                        value: s.name,
                        label: `${s.label}${s.needs_restore ? " (needs a restore)" : ""}${s.minimum_days ? ` · ${s.minimum_days}-day minimum` : ""}`,
                      })),
                    ]}
                  />
                )}
              </FormField>
            ) : (
              <p className="text-xs text-muted-foreground">This provider has no storage classes to choose from.</p>
            ))}
        </fieldset>
      )}

      {show.has("content") && (
        <fieldset className="grid gap-3">
          <legend className="pb-1 text-sm font-semibold">Content</legend>
          <ChoiceCards
            label="Content it accepts"
            value={options.acceptAll ? "all" : "some"}
            onChange={(v) => set("acceptAll", v === "all")}
            options={[
              { value: "all", title: "Everything it can hold", description: "Routing rules decide what goes where." },
              { value: "some", title: "Only some kinds", description: "Rules can’t send anything else here." },
            ]}
          />
          {!options.acceptAll && (
            <div className="grid gap-2 sm:grid-cols-2" role="group" aria-label="Kinds of content">
              {types.map((t) => (
                <ContentCheckbox
                  key={t}
                  type={t}
                  checked={options.mediaTypes.includes(t)}
                  onChange={(on) => set("mediaTypes", on ? [...options.mediaTypes, t] : options.mediaTypes.filter((x) => x !== t))}
                />
              ))}
            </div>
          )}
          {errors.mediaTypes && (
            <p className="text-[0.8rem] text-destructive" role="alert">
              {errors.mediaTypes}
            </p>
          )}
          <ul className="grid gap-0.5 text-xs text-muted-foreground" data-testid="unroutable-notes">
            {unroutableNotes(kind).map((n) => (
              <li key={n}>{n}</li>
            ))}
          </ul>
        </fieldset>
      )}

      {show.has("streaming") && (
        <fieldset className="grid gap-3">
          <legend className="pb-1 text-sm font-semibold">Streaming</legend>
          {kind === "s3" ? (
            <>
              <ChoiceCards<StreamingMode>
                label="How music from here is streamed"
                value={options.streamingMode}
                onChange={(mode) => set("streamingMode", mode)}
                columns={1}
                options={choices.map((c) => ({
                  value: c.mode,
                  title: STREAMING_LABELS[c.mode],
                  description: c.available ? STREAMING_DESCRIPTIONS[c.mode] : `${STREAMING_DESCRIPTIONS[c.mode]} ${c.reason ?? ""}`,
                  disabled: !c.available,
                }))}
              />
              <FormField label="Signed link lifetime" error={errors.urlExpiryS} hint={`How long a direct link or a gateway playback link works, ${URL_EXPIRY_MIN}–${URL_EXPIRY_MAX.toLocaleString("en-US")} seconds. The player asks for a new one when a link expires.`}>
                {(c) => <NumberInput {...c} value={options.urlExpiryS} onValueChange={(v) => set("urlExpiryS", v)} suffix="seconds" className="sm:max-w-56" />}
              </FormField>
              {linkLifetimeWarning(options.urlExpiryS, options.streamingMode) && (
                <StorageNotice tone="warning" testId="link-lifetime-warning">
                  {linkLifetimeWarning(options.urlExpiryS, options.streamingMode)}
                </StorageNotice>
              )}
            </>
          ) : (
            <p className="text-sm text-muted-foreground">{choices.find((c) => c.mode === "direct")?.reason}</p>
          )}
          <div className="grid gap-4 sm:grid-cols-2" data-testid="route-preferences">
            <FormField label="For clients on your local network" hint="Which copy plays first when a file is stored in more than one place.">
              {(c) => (
                <SelectField
                  {...c}
                  value={options.routeLocal}
                  onValueChange={(v) => set("routeLocal", v)}
                  options={(Object.keys(ROUTE_PREFERENCE_LABELS) as (keyof typeof ROUTE_PREFERENCE_LABELS)[]).map((k) => ({ value: k, label: ROUTE_PREFERENCE_LABELS[k] }))}
                />
              )}
            </FormField>
            <FormField label="For remote clients" hint={kind === "s3" ? "Prefer works best with direct streaming: remote listeners then download from the provider, not through this server." : "Remote listeners download copies here through this server."}>
              {(c) => (
                <SelectField
                  {...c}
                  value={options.routeRemote}
                  onValueChange={(v) => set("routeRemote", v)}
                  options={(Object.keys(ROUTE_PREFERENCE_LABELS) as (keyof typeof ROUTE_PREFERENCE_LABELS)[]).map((k) => ({ value: k, label: ROUTE_PREFERENCE_LABELS[k] }))}
                />
              )}
            </FormField>
          </div>
          <p className="text-xs text-muted-foreground">
            The local networks are set in Storage → Streaming. This only changes which copy is tried first; a copy that’s avoided still plays when nothing else can be read.
          </p>
        </fieldset>
      )}

      {show.has("limits") && (
        <fieldset className="grid gap-4">
          <legend className="pb-1 text-sm font-semibold">Limits and caching</legend>
          <div className="grid gap-4 sm:grid-cols-2">
            <FormField label="Requests at once" error={errors.maxConcurrency} hint="For background work such as scans and copies. Playback isn’t limited.">
              {(c) => <NumberInput {...c} value={options.maxConcurrency} onValueChange={(v) => set("maxConcurrency", v)} />}
            </FormField>
            <FormField label="Requests per second" optional error={errors.requestsPerSecond} hint="Empty for no limit.">
              {(c) => <NumberInput {...c} value={options.requestsPerSecond} onValueChange={(v) => set("requestsPerSecond", optionalNumber(v))} suffix="per s" />}
            </FormField>
          </div>
          {kind !== "local" && (
            <FormField label="Cache on this server" hint="Copies of remote music kept on this server play even when the provider is down, and save downloads.">
              {(c) => (
                <SelectField
                  {...c}
                  value={options.cachePolicy}
                  onValueChange={(cachePolicy) => set("cachePolicy", cachePolicy)}
                  options={(Object.keys(CACHE_PREFERENCE_LABELS) as (keyof typeof CACHE_PREFERENCE_LABELS)[]).map((k) => ({ value: k, label: CACHE_PREFERENCE_LABELS[k] }))}
                />
              )}
            </FormField>
          )}
          {kind !== "local" && (
            <div className="rounded-xl border px-4">
              <SwitchRow
                title="Download for analysis"
                description="Let Sonara download files from here to fingerprint and analyse them. Tags are read with small partial reads either way; turning this off saves downloads."
                control={(p) => <Switch {...p} checked={options.fetchForAnalysis} onCheckedChange={(v) => set("fetchForAnalysis", v)} />}
              />
            </div>
          )}
        </fieldset>
      )}

      {show.has("costs") && kind !== "local" && (
        <AdvancedSection title="Prices and warnings (optional)" testId="pricing-section" forceOpen={Object.keys(errors).some((k) => k.startsWith("pricing.") || k.startsWith("thresholds."))}>
          <StorageNotice tone="info">
            Estimated costs use your prices; Sonara can’t see your bill. Prices are usually set once on the provider (its pricing profile); prices here override the provider’s for this location only.
          </StorageNotice>
          <div className="grid gap-4 sm:grid-cols-3">
            <FormField label="Currency" error={errors["pricing.currency"]}>
              {(c) => <Input {...c} {...PLAIN_INPUT} value={options.pricing.currency} onChange={(e) => setPricing("currency", e.target.value.toUpperCase().slice(0, 3))} maxLength={3} className="uppercase" />}
            </FormField>
            <PriceField label="Storage per GB-month" error={errors["pricing.per_gb_month"]} value={options.pricing.per_gb_month} onChange={(v) => setPricing("per_gb_month", v)} />
            <PriceField label="Downloads per GB" error={errors["pricing.per_gb_egress"]} value={options.pricing.per_gb_egress} onChange={(v) => setPricing("per_gb_egress", v)} />
            <PriceField label="Uploads per GB" error={errors["pricing.per_gb_ingress"]} value={options.pricing.per_gb_ingress} onChange={(v) => setPricing("per_gb_ingress", v)} />
            <PriceField label="1,000 write and list requests" error={errors["pricing.per_1k_class_a"]} value={options.pricing.per_1k_class_a} onChange={(v) => setPricing("per_1k_class_a", v)} />
            <PriceField label="1,000 read requests" error={errors["pricing.per_1k_class_b"]} value={options.pricing.per_1k_class_b} onChange={(v) => setPricing("per_1k_class_b", v)} />
            <FormField label="Minimum storage days" optional error={errors["pricing.minimum_storage_days"]} hint="Files deleted sooner are charged as if kept this long.">
              {(c) => <NumberInput {...c} value={options.pricing.minimum_storage_days} onValueChange={(v) => setPricing("minimum_storage_days", optionalNumber(v))} suffix="days" />}
            </FormField>
          </div>
          <div className="grid gap-4 sm:grid-cols-2">
            <FormField label="Warn above this monthly cost" optional error={errors["thresholds.monthly_cost_warning"]} hint="Administrators are notified when the estimate for the month passes it.">
              {(c) => <NumberInput {...c} value={options.thresholds.monthly_cost_warning} onValueChange={(v) => setThreshold("monthly_cost_warning", optionalNumber(v))} suffix={options.pricing.currency || undefined} />}
            </FormField>
            <FormField
              label="Daily download limit"
              optional
              error={errors["thresholds.daily_egress_gb_limit"]}
              hint="Counts what Sonara downloads itself. Direct streaming isn’t counted unless you count its estimates below."
            >
              {(c) => <NumberInput {...c} value={options.thresholds.daily_egress_gb_limit} onValueChange={(v) => setThreshold("daily_egress_gb_limit", optionalNumber(v))} suffix="GB" />}
            </FormField>
          </div>
          <SwitchRow
            className="pb-0"
            title="Count direct streaming’s estimates"
            description="Adds what signed links are estimated to have transferred to the limit and the cost warning. Sonara never sees those bytes, so it’s an estimate."
            control={(p) => <Switch {...p} checked={Boolean(options.thresholds.count_estimated)} onCheckedChange={(v) => setThreshold("count_estimated", v)} data-testid="count-estimated" />}
          />
          <SwitchRow
            className="pb-0"
            title="Pause background work above the limits"
            description="Scans, prefetching, analysis downloads and copies wait until the next day or billing period. Playback is never paused."
            control={(p) => <Switch {...p} checked={options.thresholds.restrict_background} onCheckedChange={(v) => setThreshold("restrict_background", v)} />}
          />
        </AdvancedSection>
      )}
    </div>
  );
}

function PriceField({ label, value, onChange, error }: { label: string; value: number | null; onChange: (v: number | null) => void; error?: string }) {
  return (
    <FormField label={label} optional error={error}>
      {(c) => <NumberInput {...c} value={value} onValueChange={(v) => onChange(optionalNumber(v))} />}
    </FormField>
  );
}

function ContentCheckbox({ type, checked, onChange }: { type: StorageContentType; checked: boolean; onChange: (on: boolean) => void }) {
  const id = useId();
  return (
    <div className="flex items-center gap-2 rounded-lg border px-3 py-2">
      <Checkbox id={id} checked={checked} onCheckedChange={(v) => onChange(v === true)} />
      <Label htmlFor={id} className="text-sm font-normal">
        {CONTENT_TYPE_LABELS[type]}
      </Label>
    </div>
  );
}

