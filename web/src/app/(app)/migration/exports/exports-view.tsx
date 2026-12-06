"use client";

/**
 * Sonara Migration (Phase 38), MP: the Exports page (`/migration/exports`, §54.43-54.45). Export your own data (and,
 * for administrators, server data) as JSON, CSV, M3U8, XSPF or a Sonara migration bundle; downloads expire after a
 * week. Administrators also see this installation's id, which bundles name so data moved back never duplicates.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Download, FileArchive, PackageOpen, Trash2 } from "lucide-react";
import { useId, useState } from "react";
import { toast } from "sonner";
import { SettingsSection } from "@/components/settings/settings-section";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { CopyButton } from "@/components/ui/copy-button";
import { SelectField, type Option } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { EmptyState, ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { ToneBadge, type Tone } from "@/components/ui/tone-badge";
import { usersApi } from "@/lib/api/endpoints";
import { errorMessage, isApiError } from "@/lib/api/errors";
import type { UUID } from "@/lib/api/types";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import {
  EXPORT_CATEGORY_LABELS,
  EXPORT_FORMATS,
  EXPORT_STATE_LABELS,
  exportableCategories,
  exportDownloadUrl,
  exportRequest,
  formatHasPaths,
  hasActiveExports,
  portableApi,
  portableKeys,
  type ExportCategory,
  type ExportState,
  type ExportView,
  type PathMode,
} from "@/lib/migration/portable";
import type { ExportFormat, ExportScope } from "@/lib/migration/types";
import { formatBytes, formatDateTime, formatRelativeTime } from "@/lib/utils/format";

const STATE_TONES: Record<ExportState, Tone> = {
  queued: "neutral",
  running: "neutral",
  ready: "good",
  failed: "bad",
  expired: "neutral",
  deleted: "neutral",
};

const FORMAT_LABELS: Record<ExportFormat, string> = Object.fromEntries(EXPORT_FORMATS.map((f) => [f.value, f.label])) as Record<ExportFormat, string>;

export function ExportsView() {
  const user = useCurrentUser();
  const canManage = hasPermission(user, "migration.manage");
  return (
    <div className="grid min-w-0 gap-5" data-testid="migration-exports">
      <div className="grid gap-1">
        <h2 className="text-lg font-semibold tracking-tight">Exports</h2>
        <p className="max-w-2xl text-sm text-muted-foreground text-pretty">
          Take your data with you: to another Sonara server as a migration bundle, or to other apps as JSON, CSV or playlist files. Exports are written in the
          background and can be downloaded for a week. Passwords and connection secrets are never exported.
        </p>
      </div>
      <NewExport canManage={canManage} canPickAccounts={hasPermission(user, "users.manage")} />
      <ExportList canManage={canManage} userId={user.id} />
      {canManage && <InstanceCard />}
    </div>
  );
}

// --- new export ------------------------------------------------------------------------------------------------------

function NewExport({ canManage, canPickAccounts }: { canManage: boolean; canPickAccounts: boolean }) {
  const id = useId();
  const queryClient = useQueryClient();
  const [scope, setScope] = useState<ExportScope>("personal");
  const [format, setFormat] = useState<ExportFormat>("bundle");
  const [picked, setPicked] = useState<ExportCategory[]>([]);
  const [paths, setPaths] = useState<PathMode>("relative");
  const [prefix, setPrefix] = useState("");
  const [everyone, setEveryone] = useState(true);
  const [accounts, setAccounts] = useState<UUID[]>([]);

  const offered = exportableCategories(scope, format);
  const categories = picked.filter((c) => offered.includes(c));
  const serverBundle = scope === "server" && format === "bundle";
  const prefixError = formatHasPaths(format) && paths === "mapped" && !prefix.trim() ? "Enter the folder your other app finds this library in." : null;
  const accountsError = serverBundle && !everyone && accounts.length === 0 ? "Choose at least one account." : null;

  const create = useMutation({
    mutationFn: async (): Promise<unknown> => {
      const request = exportRequest({
        scope,
        format,
        categories,
        options: { paths, path_prefix: prefix, ...(serverBundle && !everyone ? { users: accounts } : {}) },
      });
      return request.kind === "bundle" ? portableApi.createBundle(request.body) : portableApi.createExport(request.body);
    },
    onSuccess: () => {
      toast.success("Export started. It appears below and can be downloaded once it’s ready.");
      void queryClient.invalidateQueries({ queryKey: ["migration", "exports"] });
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t start the export.")),
  });

  const pathOptions: Option<PathMode>[] = [
    { value: "relative", label: "Relative to the library folder" },
    { value: "mapped", label: "Under a folder I give" },
    ...(canManage ? [{ value: "absolute" as const, label: "Full paths on this server" }] : []),
  ];

  return (
    <SettingsSection title="New export" description="Choose what to export and how. Each kind of data can be chosen on its own.">
      <form
        className="grid gap-5"
        onSubmit={(event) => {
          event.preventDefault();
          if (categories.length && !prefixError && !accountsError) create.mutate();
        }}
      >
        {canManage && (
          <fieldset className="grid gap-2">
            <legend className="mb-1 text-sm font-medium">Whose data</legend>
            <RadioGroup value={scope} onValueChange={(value) => setScope(value === "server" ? "server" : "personal")} className="grid gap-2 sm:grid-cols-2">
              <Choice id={`${id}-personal`} value="personal" label="Your own" hint="Your playlists, likes, ratings, history and settings." />
              <Choice id={`${id}-server`} value="server" label="This server" hint="The library and, in a bundle, the accounts you choose." />
            </RadioGroup>
          </fieldset>
        )}
        <fieldset className="grid gap-2">
          <legend className="mb-1 text-sm font-medium">Format</legend>
          <RadioGroup value={format} onValueChange={(value) => setFormat(value as ExportFormat)} className="grid gap-2 sm:grid-cols-2">
            {EXPORT_FORMATS.map((f) => (
              <Choice key={f.value} id={`${id}-format-${f.value}`} value={f.value} label={f.label} hint={f.description} />
            ))}
          </RadioGroup>
        </fieldset>
        <fieldset className="grid gap-2">
          <legend className="mb-1 text-sm font-medium">What to export</legend>
          {offered.length === 0 ? (
            <p className="text-sm text-muted-foreground">This format can’t hold this server’s data. Choose another format.</p>
          ) : (
            <>
              <div className="flex flex-wrap gap-2">
                <Button type="button" variant="outline" size="sm" onClick={() => setPicked([...offered])}>
                  Select all
                </Button>
                <Button type="button" variant="outline" size="sm" onClick={() => setPicked([])} disabled={categories.length === 0}>
                  Clear
                </Button>
              </div>
              <ul className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
                {offered.map((category) => {
                  const checkboxId = `${id}-category-${category}`;
                  return (
                    <li key={category} className="flex items-center gap-2">
                      <Checkbox
                        id={checkboxId}
                        checked={categories.includes(category)}
                        onCheckedChange={(on) => setPicked((now) => (on === true ? [...now.filter((c) => c !== category), category] : now.filter((c) => c !== category)))}
                      />
                      <Label htmlFor={checkboxId} className="font-normal">
                        {EXPORT_CATEGORY_LABELS[category]}
                      </Label>
                    </li>
                  );
                })}
              </ul>
              {serverBundle && categories.includes("media") && (
                <p className="text-sm text-muted-foreground">Audio files make the bundle about as large as your library. Each file’s checksum goes in with it.</p>
              )}
            </>
          )}
        </fieldset>
        {formatHasPaths(format) && (
          <div className="grid gap-4 sm:grid-cols-2">
            <FormField label="Where files are" hint="How the playlist files point to each recording’s file. Recordings without a file are listed as comments.">
              {(control) => <SelectField {...control} value={paths} onValueChange={setPaths} options={pathOptions} />}
            </FormField>
            {paths === "mapped" && (
              <FormField label="Folder" error={prefixError} hint="For example /mnt/music or D:\Music.">
                {(control) => <Input {...control} value={prefix} onChange={(event) => setPrefix(event.target.value)} maxLength={500} autoComplete="off" />}
              </FormField>
            )}
          </div>
        )}
        {serverBundle && (
          <AccountsChoice
            canPick={canPickAccounts}
            everyone={everyone}
            onEveryone={setEveryone}
            accounts={accounts}
            onAccounts={setAccounts}
            error={accountsError}
          />
        )}
        <div className="flex flex-wrap items-center gap-3">
          <Button type="submit" disabled={categories.length === 0 || !!prefixError || !!accountsError || create.isPending}>
            <FileArchive aria-hidden />
            {create.isPending ? "Starting…" : "Start export"}
          </Button>
          {categories.length === 0 && offered.length > 0 && <span className="text-sm text-muted-foreground">Choose at least one kind of data.</span>}
        </div>
      </form>
    </SettingsSection>
  );
}

function Choice({ id, value, label, hint }: { id: string; value: string; label: string; hint: string }) {
  return (
    <div className="flex items-start gap-2 rounded-lg border p-3">
      <RadioGroupItem id={id} value={value} className="mt-0.5" aria-describedby={`${id}-hint`} />
      <div className="grid gap-0.5">
        <Label htmlFor={id}>{label}</Label>
        <p id={`${id}-hint`} className="text-xs text-muted-foreground">
          {hint}
        </p>
      </div>
    </div>
  );
}

function AccountsChoice({
  canPick,
  everyone,
  onEveryone,
  accounts,
  onAccounts,
  error,
}: {
  canPick: boolean;
  everyone: boolean;
  onEveryone: (everyone: boolean) => void;
  accounts: UUID[];
  onAccounts: (accounts: UUID[]) => void;
  error: string | null;
}) {
  const id = useId();
  const people = useQuery({ queryKey: ["users", "list", "migration-bundle"], queryFn: () => usersApi.list({ limit: 200 }), enabled: canPick && !everyone });
  if (!canPick) {
    return <p className="text-sm text-muted-foreground">The bundle holds the personal data of every active account.</p>;
  }
  return (
    <fieldset className="grid gap-2">
      <legend className="mb-1 text-sm font-medium">Accounts</legend>
      <RadioGroup value={everyone ? "everyone" : "chosen"} onValueChange={(value) => onEveryone(value === "everyone")} className="grid gap-2 sm:grid-cols-2">
        <Choice id={`${id}-everyone`} value="everyone" label="Every active account" hint="Each person’s playlists, likes, ratings, history and settings." />
        <Choice id={`${id}-chosen`} value="chosen" label="Accounts I choose" hint="Only their personal data goes in. Passwords are never copied." />
      </RadioGroup>
      {!everyone &&
        (people.isPending ? (
          <LoadingRegion label="Loading accounts">
            <ListSkeleton rows={2} />
          </LoadingRegion>
        ) : people.isError ? (
          <ErrorState error={people.error} title="Couldn’t load the accounts" onRetry={() => void people.refetch()} />
        ) : (
          <>
            <ul className="grid max-h-64 gap-2 overflow-y-auto rounded-lg border p-3 sm:grid-cols-2" aria-describedby={error ? `${id}-error` : undefined}>
              {people.data.items.map((person) => {
                const checkboxId = `${id}-user-${person.id}`;
                return (
                  <li key={person.id} className="flex items-center gap-2">
                    <Checkbox
                      id={checkboxId}
                      checked={accounts.includes(person.id)}
                      onCheckedChange={(on) => onAccounts(on === true ? [...accounts.filter((a) => a !== person.id), person.id] : accounts.filter((a) => a !== person.id))}
                    />
                    <Label htmlFor={checkboxId} className="min-w-0 font-normal">
                      <span className="truncate">{person.display_name || person.username}</span>
                      {!person.is_active && <span className="text-muted-foreground"> (inactive)</span>}
                    </Label>
                  </li>
                );
              })}
            </ul>
            {people.data.next_cursor && <p className="text-xs text-muted-foreground">Showing the first 200 accounts.</p>}
            {error && (
              <p id={`${id}-error`} className="text-[0.8rem] text-destructive" role="alert">
                {error}
              </p>
            )}
          </>
        ))}
    </fieldset>
  );
}

// --- the list --------------------------------------------------------------------------------------------------------

function ExportList({ canManage, userId }: { canManage: boolean; userId: UUID }) {
  const switchId = useId();
  const [everyone, setEveryone] = useState(false);
  const all = canManage && everyone;
  const exportsQuery = useQuery({
    queryKey: portableKeys.exports(all),
    queryFn: () => portableApi.exports(all),
    refetchInterval: (query) => (hasActiveExports(query.state.data?.items ?? []) ? 3000 : false),
  });
  return (
    <SettingsSection title={all ? "Everyone’s exports" : "Your exports"} description="Downloads expire a week after they’re written; their files are then deleted.">
      {canManage && (
        <div className="flex items-center gap-2">
          <Switch id={switchId} checked={everyone} onCheckedChange={setEveryone} />
          <Label htmlFor={switchId}>Show everyone’s exports</Label>
        </div>
      )}
      {exportsQuery.isPending ? (
        <LoadingRegion label="Loading exports">
          <ListSkeleton rows={3} />
        </LoadingRegion>
      ) : exportsQuery.isError ? (
        <ErrorState error={exportsQuery.error} title="Couldn’t load the exports" onRetry={() => void exportsQuery.refetch()} />
      ) : exportsQuery.data.items.length === 0 ? (
        <EmptyState icon={PackageOpen} title="No exports yet" description="Exports you start appear here while they’re written and until they expire." />
      ) : (
        <ul className="grid gap-2" aria-live="polite">
          {exportsQuery.data.items.map((item) => (
            <ExportRow key={item.id} item={item} mine={item.owner_id === userId} />
          ))}
        </ul>
      )}
    </SettingsSection>
  );
}

function exportDetail(item: ExportView): string {
  const parts: string[] = [`Started ${formatDateTime(item.created_at)}`];
  if (item.size_bytes) parts.push(formatBytes(item.size_bytes));
  if (item.state === "ready" && item.expires_at) parts.push(`expires ${formatRelativeTime(item.expires_at)}`);
  return parts.join(" · ");
}

function ExportRow({ item, mine }: { item: ExportView; mine: boolean }) {
  const queryClient = useQueryClient();
  const [confirming, setConfirming] = useState(false);
  const running = item.state === "queued" || item.state === "running";
  const remove = useMutation({
    mutationFn: () => portableApi.deleteExport(item.id),
    onSuccess: () => {
      toast.success(running ? "Export cancelled." : "Export deleted.");
      void queryClient.invalidateQueries({ queryKey: ["migration", "exports"] });
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t delete the export.")),
  });
  const title = `${FORMAT_LABELS[item.format] ?? item.format}${item.scope === "server" ? " · this server" : ""}`;
  const records = Object.values(item.counts ?? {}).reduce((sum, value) => sum + (typeof value === "number" ? value : 0), 0);
  return (
    <li className="flex flex-wrap items-start gap-3 rounded-xl border p-3" data-testid="migration-export">
      <div className="grid min-w-0 flex-1 basis-64 gap-1">
        <div className="flex flex-wrap items-center gap-2">
          <span className="font-medium">{title}</span>
          <ToneBadge tone={STATE_TONES[item.state]}>{EXPORT_STATE_LABELS[item.state]}</ToneBadge>
          {!mine && <ToneBadge tone="neutral">Someone else’s</ToneBadge>}
        </div>
        <p className="text-sm text-muted-foreground">{item.categories.map((c) => EXPORT_CATEGORY_LABELS[c] ?? c).join(", ")}</p>
        <p className="text-xs text-muted-foreground">
          {exportDetail(item)}
          {item.state === "ready" && records > 0 ? ` · ${records.toLocaleString()} records` : ""}
        </p>
        {item.state === "failed" && item.error && <p className="text-sm text-destructive">{item.error}</p>}
      </div>
      <div className="flex flex-wrap gap-2">
        {item.downloadable && (
          <Button asChild size="sm">
            <a href={exportDownloadUrl(item.id)} download={item.filename ?? true}>
              <Download aria-hidden />
              Download
              <span className="sr-only"> {title}</span>
            </a>
          </Button>
        )}
        {item.state !== "deleted" && item.state !== "expired" && (
          <Button variant="outline" size="sm" onClick={() => setConfirming(true)} disabled={remove.isPending}>
            <Trash2 aria-hidden />
            {running ? "Cancel" : "Delete"}
            <span className="sr-only"> {title}</span>
          </Button>
        )}
      </div>
      <ConfirmDialog
        open={confirming}
        onOpenChange={setConfirming}
        title={running ? "Cancel this export?" : "Delete this export?"}
        description={running ? "It stops and what was written so far is deleted." : "Its file is deleted now. Nothing else changes."}
        confirmLabel={running ? "Cancel export" : "Delete"}
        destructive
        onConfirm={() => remove.mutateAsync()}
      />
    </li>
  );
}

// --- this installation -----------------------------------------------------------------------------------------------

function InstanceCard() {
  const instance = useQuery({ queryKey: portableKeys.instance, queryFn: portableApi.instance, retry: false, staleTime: 5 * 60_000 });
  if (instance.isPending) return null;
  if (instance.isError) {
    if (isApiError(instance.error) && instance.error.status === 404) return null;
    return <ErrorState error={instance.error} title="Couldn’t load this server’s id" onRetry={() => void instance.refetch()} />;
  }
  const info = instance.data;
  return (
    <SettingsSection
      title="This server"
      description="Bundles name the server they were exported from. When data comes back here, from this server or by way of another one, what is still here is skipped instead of duplicated."
    >
      <dl className="grid gap-x-6 gap-y-3 text-sm sm:grid-cols-2">
        <div className="grid gap-1 sm:col-span-2">
          <dt className="text-muted-foreground">Server id</dt>
          <dd className="flex flex-wrap items-center gap-2">
            <code className="rounded bg-muted px-2 py-1 font-mono text-xs break-all" data-testid="migration-instance-id">
              {info.instance_id}
            </code>
            <CopyButton value={info.instance_id} label="Copy server id" />
          </dd>
        </div>
        <div>
          <dt className="text-muted-foreground">Sonara</dt>
          <dd className="font-medium">{info.sonara_version}</dd>
        </div>
        <div>
          <dt className="text-muted-foreground">Bundle format</dt>
          <dd className="font-medium">
            Version {info.bundle_format_version} ({info.bundle_suffix})
          </dd>
        </div>
      </dl>
    </SettingsSection>
  );
}
