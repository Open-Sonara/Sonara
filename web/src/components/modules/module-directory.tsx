"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, BookOpen, ChevronDown, Download, ExternalLink, RefreshCw, Search } from "lucide-react";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { toast } from "sonner";
import { SettingsSection } from "@/components/settings/settings-section";
import { Button } from "@/components/ui/button";
import { CopyButton } from "@/components/ui/copy-button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { SelectField } from "@/components/ui/fields";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { modulesApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import type { DirectoryEntry, DirectoryRelease, ModuleDirectory, ModuleRegistry } from "@/lib/api/types";
import {
  categoriesOf,
  compatibilityText,
  DIRECTORY_SETTINGS,
  directoryStatus,
  humanizeCategory,
  installDirectory,
  MODULE_DIRECTORIES_DOCS,
  PROJECT_DIRECTORIES,
  PROJECT_REGISTRY,
  reviewBadge,
  safeLink,
  sourceBadge,
  supportedText,
  visibleEntries,
  type SourceFilter,
} from "@/lib/modules/directory";
import { isStaticModule } from "@/lib/modules/modules";
import { cn } from "@/lib/utils";
import { formatDate, formatDateTime } from "@/lib/utils/format";
import { PermissionText } from "./permission-text";

export const REGISTRY_KEY = ["modules", "registry"] as const;

export function useRegistry(enabled = true) {
  return useQuery({ queryKey: REGISTRY_KEY, queryFn: modulesApi.registry, enabled, staleTime: 60_000 });
}

function External({ href, children }: { href: string | null | undefined; children: React.ReactNode }) {
  const url = safeLink(href);
  if (!url) return null;
  return (
    <a href={url} target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-1 text-brand-text underline-offset-4 hover:underline">
      {children}
      <ExternalLink className="size-3" aria-hidden />
      <span className="sr-only">(opens in a new tab)</span>
    </a>
  );
}

function NotConfigured() {
  return (
    <div className="grid gap-3 text-sm" data-testid="directory-not-configured">
      <p className="font-medium">No module directory is configured, so modules are registered by their manifest address.</p>
      <p className="text-muted-foreground text-pretty">
        To browse modules (and themes and templates) here, set the Sonara registry under{" "}
        <a href="#directory-settings" className="text-brand-text underline-offset-4 hover:underline">
          Directory addresses
        </a>{" "}
        below (“Fill in the Sonara registry” enters the project’s address and keys). On the server, <code className="font-mono text-xs">{DIRECTORY_SETTINGS.registry}</code> with{" "}
        <code className="font-mono text-xs">SONARA_REGISTRY_PUBLIC_KEY</code> and <code className="font-mono text-xs">SONARA_OFFICIAL_PUBLIC_KEY</code> does the same.
      </p>
      <dl className="grid gap-2">
        <div className="grid gap-0.5">
          <dt className="text-xs font-medium text-muted-foreground">The Sonara registry</dt>
          <dd className="flex min-w-0 flex-wrap items-center gap-2">
            <code className="min-w-0 font-mono text-xs break-all">{PROJECT_REGISTRY.url}</code>
          </dd>
        </div>
        <div className="grid gap-0.5">
          <dt className="text-xs font-medium text-muted-foreground">The project’s official directory</dt>
          <dd className="flex min-w-0 flex-wrap items-center gap-2">
            <code className="min-w-0 font-mono text-xs break-all">{PROJECT_DIRECTORIES.official}</code>
          </dd>
        </div>
        <div className="grid gap-0.5">
          <dt className="text-xs font-medium text-muted-foreground">The project’s community directory</dt>
          <dd className="flex min-w-0 flex-wrap items-center gap-2">
            <code className="min-w-0 font-mono text-xs break-all">{PROJECT_DIRECTORIES.community}</code>
          </dd>
        </div>
      </dl>
      <p>
        <External href={MODULE_DIRECTORIES_DOCS}>
          <BookOpen className="size-3.5" aria-hidden /> How module directories work
        </External>
      </p>
    </div>
  );
}

function DirectoryCard({ dir }: { dir: ModuleDirectory }) {
  const status = directoryStatus(dir, (iso) => formatDateTime(iso));
  return (
    <li className="grid min-w-0 gap-1.5 rounded-xl border bg-background/40 p-3 text-sm" data-testid="directory-status" data-kind={dir.kind}>
      <div className="flex min-w-0 flex-wrap items-center gap-2">
        <span className="font-medium">{status.title}</span>
        {dir.kind === "registry" && <span className="text-xs text-muted-foreground">modules, themes and templates</span>}
        {dir.name && <span className="text-muted-foreground">· {dir.name}</span>}
        <ToneBadge tone={status.tone}>{status.state}</ToneBadge>
      </div>
      {dir.configured && (
        <p className="text-xs text-muted-foreground break-all">
          {dir.url} · {dir.module_count} module{dir.module_count === 1 ? "" : "s"}
          {dir.kind === "registry" ? ` · ${dir.theme_count ?? 0} theme${dir.theme_count === 1 ? "" : "s"} · ${dir.template_count ?? 0} template${dir.template_count === 1 ? "" : "s"}` : ""}
          {dir.fetched_at ? ` · fetched ${formatDateTime(dir.fetched_at)}` : ""}
        </p>
      )}
      {status.warning && (
        <p role="status" className="flex items-start gap-2 text-xs text-warning">
          <AlertTriangle className="mt-0.5 size-3.5 shrink-0" aria-hidden /> {status.warning}
        </p>
      )}
      {dir.skipped.length > 0 && (
        <details className="text-xs" data-testid="directory-skipped">
          <summary className="cursor-pointer text-muted-foreground">
            {dir.skipped.length} entr{dir.skipped.length === 1 ? "y" : "ies"} couldn’t be read
          </summary>
          <ul className="mt-1 grid gap-1 pl-4">
            {dir.skipped.map((s, i) => (
              <li key={`${s.position}-${i}`} className="list-disc">
                <span className="font-mono">{s.id ?? `#${s.position + 1}`}</span>: {s.problems.join(" ")}
              </li>
            ))}
          </ul>
        </details>
      )}
      {(dir.newer ?? 0) > 0 && (
        <p className="text-xs text-muted-foreground" data-testid="directory-newer">
          {dir.newer} entr{dir.newer === 1 ? "y needs" : "ies need"} a newer version of Sonara
        </p>
      )}
    </li>
  );
}

function InstallDialog({ entry, release, onClose }: { entry: DirectoryEntry; release: DirectoryRelease | null; onClose: () => void }) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const [problem, setProblem] = useState<string | null>(null);
  const target = release ?? entry.releases.find((r) => r.version === entry.latest_compatible) ?? null;
  const updating = Boolean(entry.installed_version);
  const review = reviewBadge(entry.security_review);
  const directory = installDirectory(entry.directory);
  // What the release asks for, checked like an install (checksum, signature, compatibility); nothing is registered.
  const preview = useQuery({
    queryKey: [...REGISTRY_KEY, "preview", entry.id, target?.version ?? null, directory ?? null],
    queryFn: () => modulesApi.previewFromRegistry(entry.id, { ...(target ? { version: target.version } : {}), ...(directory ? { directory } : {}) }),
    enabled: Boolean(target),
    retry: false,
    staleTime: 60_000,
  });
  // The release says how it runs (Phase 26 registries); otherwise the checked manifest does.
  const interfaceOnly = target?.runtime === "static" || (preview.data ? isStaticModule(preview.data.manifest) : false);
  const install = useMutation({
    mutationFn: () => modulesApi.installFromRegistry(entry.id, { ...(release ? { version: release.version } : {}), ...(directory ? { directory } : {}) }),
    onSuccess: (r) => {
      // Not the release previews: each one makes the server download and check the manifest again.
      void queryClient.invalidateQueries({ queryKey: ["modules"], predicate: (q) => !q.queryKey.includes("preview") });
      toast.success(r.action === "updated" ? `${r.module.name} is now on version ${r.module.version}. Review any new permissions.` : `${r.module.name} is registered, switched off. Review its permissions, then enable it.`);
      onClose();
      router.push(`/settings/modules/${encodeURIComponent(r.module.id)}`);
    },
    onError: (e) => setProblem(errorMessage(e, "Couldn’t install the module.")),
  });
  return (
    <Dialog open onOpenChange={(o) => !o && !install.isPending && onClose()}>
      <DialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-lg" data-testid="install-module">
        <DialogHeader>
          <DialogTitle>
            {updating ? "Update" : "Install"} {entry.name}
            {target ? ` ${target.version}` : ""}?
          </DialogTitle>
          <DialogDescription>
            Sonara downloads the release’s manifest, checks its checksum{target?.manifest_signature ? " and signature" : ""}, and registers the module switched off, with its permissions waiting for your review.
          </DialogDescription>
        </DialogHeader>
        <div className="grid gap-2 text-sm">
          {preview.isPending && target ? (
            <p className="text-xs text-muted-foreground">Checking the release…</p>
          ) : interfaceOnly ? (
            <p data-testid="install-static">
              {entry.name} is interface only: there’s no service to run. Its files come from the address in its manifest, and Sonara downloads and checks them when you enable it.
            </p>
          ) : (
            <p>
              Sonara doesn’t run containers: you run the module’s image yourself, next to Sonara.
              {target?.image ? "" : " This release doesn’t name an image; see its documentation."}
            </p>
          )}
          {preview.isError && (
            <p className="text-xs text-muted-foreground" data-testid="install-preview-problem">
              Couldn’t check the release first: {errorMessage(preview.error, "the directory didn’t answer.")}
            </p>
          )}
          {preview.data && (
            <section className="grid gap-1" aria-labelledby={`install-permissions-${entry.id}`} data-testid="install-permissions">
              <h3 id={`install-permissions-${entry.id}`} className="text-sm font-semibold">
                Permissions it asks for
              </h3>
              {preview.data.permissions.length === 0 ? (
                <p className="text-sm text-muted-foreground">None.</p>
              ) : (
                <ul className="grid gap-1">
                  {preview.data.permissions.map((p) => (
                    <li key={p.id}>
                      <PermissionText id={p.id} description={p.description} />
                    </li>
                  ))}
                </ul>
              )}
              {!preview.data.compatible && preview.data.problems.length > 0 && <p className="text-xs text-destructive">{preview.data.problems.join(" ")}</p>}
            </section>
          )}
          {!interfaceOnly && target?.image && (
            <div className="flex min-w-0 flex-wrap items-center gap-2">
              <code className="min-w-0 flex-1 rounded-lg border bg-background/60 px-2 py-1 font-mono text-xs break-all">{target.image_digest ? `${target.image}@${target.image_digest}` : target.image}</code>
              <CopyButton value={target.image_digest ? `${target.image}@${target.image_digest}` : target.image} label="Copy the image" className="h-8" />
            </div>
          )}
          {!entry.official && (
            <div className="grid gap-1 rounded-xl border border-warning/40 bg-warning/10 p-3" data-testid="install-community-warning">
              <p>{entry.directory === "official" ? "This entry comes from the official directory, but its signature couldn’t be verified." : "This is a community module. It isn’t maintained by the Sonara project."}</p>
              <p className="flex flex-wrap items-center gap-2 text-xs">
                <ToneBadge tone={review.tone}>{review.label}</ToneBadge>
                {entry.security_review?.reviewer && <span>by {entry.security_review.reviewer}</span>}
                {entry.security_review?.reviewed_at && <span>on {formatDate(entry.security_review.reviewed_at)}</span>}
              </p>
            </div>
          )}
          {problem && (
            <p role="alert" className="text-sm text-destructive" data-testid="install-problem">
              {problem}
            </p>
          )}
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={onClose} disabled={install.isPending}>
            Cancel
          </Button>
          <Button onClick={() => install.mutate()} disabled={install.isPending || !target}>
            <Download aria-hidden /> {install.isPending ? "Working…" : updating ? "Update" : "Install"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function Releases({ entry, onInstall }: { entry: DirectoryEntry; onInstall: (r: DirectoryRelease) => void }) {
  return (
    <ol className="grid gap-2" data-testid="directory-releases" aria-label={`Releases of ${entry.name}`}>
      {entry.releases.map((r) => {
        const installed = entry.installed_version === r.version;
        const image = r.image ? (r.image_digest ? `${r.image}@${r.image_digest}` : r.image) : null;
        return (
          <li key={r.version} className="grid min-w-0 gap-1 rounded-lg border bg-background/40 p-2.5 text-sm">
            <div className="flex min-w-0 flex-wrap items-center gap-2">
              <span className="font-medium">{r.version}</span>
              {r.released_at && <span className="text-xs text-muted-foreground">{formatDate(r.released_at)}</span>}
              {installed && <ToneBadge tone="good">Installed</ToneBadge>}
              {r.problems.length > 0 && <ToneBadge tone="bad">Can’t run here</ToneBadge>}
              <span className="ml-auto">
                {!installed && (
                  <Button size="sm" variant="outline" disabled={r.problems.length > 0} onClick={() => onInstall(r)} aria-label={`${entry.installed_version ? "Switch to" : "Install"} ${r.version} of ${entry.name}`}>
                    <Download aria-hidden /> {entry.installed_version ? "Switch to" : "Install"} {r.version}
                  </Button>
                )}
              </span>
            </div>
            <p className="text-xs text-muted-foreground">{supportedText(r)}</p>
            {r.notes && <p className="text-xs whitespace-pre-line text-pretty">{r.notes}</p>}
            {r.problems.length > 0 && <p className="text-xs text-destructive">{r.problems.join(" ")}</p>}
            <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1 text-xs">
              <External href={r.changelog_url}>Changelog</External>
              {image && (
                <span className="flex min-w-0 items-center gap-1">
                  <code className="min-w-0 font-mono break-all">{image}</code>
                  <CopyButton value={image} label="Copy" className="h-7 px-2 text-xs" />
                </span>
              )}
            </div>
          </li>
        );
      })}
    </ol>
  );
}

/** The release an install would take: the newest compatible one, else the newest. */
function latestRelease(entry: DirectoryEntry): DirectoryRelease | null {
  return entry.releases.find((r) => r.version === entry.latest_compatible) ?? entry.releases[0] ?? null;
}

function EntryCard({ entry, open, onToggle }: { entry: DirectoryEntry; open: boolean; onToggle: () => void }) {
  const [installing, setInstalling] = useState<{ release: DirectoryRelease | null } | null>(null);
  const source = sourceBadge(entry);
  const review = reviewBadge(entry.security_review);
  const incompatible = compatibilityText(entry);
  const upToDate = Boolean(entry.installed_version) && !entry.update_available;
  return (
    <li id={`directory-${entry.id}`} className={cn("grid min-w-0 gap-2 rounded-xl border bg-background/40 p-3", open && "border-brand/50")} data-testid="directory-entry">
      <div className="flex min-w-0 flex-wrap items-start gap-2">
        <div className="grid min-w-0 flex-1 basis-56 gap-0.5">
          <p className="flex min-w-0 flex-wrap items-baseline gap-2">
            <span className="font-medium">{entry.name}</span>
            <span className="font-mono text-xs text-muted-foreground break-all">{entry.id}</span>
          </p>
          <p className="text-xs text-muted-foreground">{[entry.author && `By ${entry.author}`, entry.license && `License: ${entry.license}`, entry.latest && `Latest ${entry.latest}`].filter(Boolean).join(" · ")}</p>
        </div>
        <div className="flex flex-wrap gap-1">
          {!incompatible && !upToDate && (
            <Button size="sm" onClick={() => setInstalling({ release: null })} data-testid="directory-install">
              <Download aria-hidden /> {entry.update_available ? `Update to ${entry.update_available}` : "Install"}
            </Button>
          )}
          <Button size="sm" variant="ghost" aria-expanded={open} aria-controls={`releases-${entry.id}`} onClick={onToggle}>
            <ChevronDown className={cn("transition-transform motion-reduce:transition-none", open && "rotate-180")} aria-hidden /> Details
          </Button>
        </div>
      </div>
      {entry.description && <p className="text-sm text-pretty">{entry.description}</p>}
      <div className="flex flex-wrap items-center gap-1.5">
        <ToneBadge tone={source.tone}>{source.label}</ToneBadge>
        <ToneBadge tone={review.tone}>{review.label}</ToneBadge>
        {entry.installed_version && (
          <ToneBadge tone="neutral">
            Installed {entry.installed_version}
            {entry.installed_status ? ` · ${entry.installed_status}` : ""}
          </ToneBadge>
        )}
        {entry.update_available && <ToneBadge tone="warning">Update available: {entry.update_available}</ToneBadge>}
        {latestRelease(entry)?.runtime === "static" && <ToneBadge tone="neutral">No service</ToneBadge>}
        {entry.categories.map((c) => (
          <span key={c} className="rounded-md bg-muted px-1.5 py-px text-[0.7rem] text-muted-foreground">
            {humanizeCategory(c)}
          </span>
        ))}
      </div>
      {incompatible && <p className="text-xs text-destructive">{incompatible}</p>}
      {entry.security_review && (entry.security_review.reviewer || entry.security_review.notes || entry.security_review.report_url) && (
        <p className="text-xs text-muted-foreground">
          Review{entry.security_review.reviewer ? ` by ${entry.security_review.reviewer}` : ""}
          {entry.security_review.reviewed_at ? ` on ${formatDate(entry.security_review.reviewed_at)}` : ""}
          {entry.security_review.notes ? `: ${entry.security_review.notes}` : ""}{" "}
          <External href={entry.security_review.report_url}>Report</External>
        </p>
      )}
      <div className="flex flex-wrap gap-x-3 gap-y-1 text-xs">
        <External href={entry.repository}>Repository</External>
        <External href={entry.documentation}>Documentation</External>
        <External href={entry.homepage}>Homepage</External>
      </div>
      {open && (
        <div id={`releases-${entry.id}`}>
          <Releases entry={entry} onInstall={(release) => setInstalling({ release })} />
        </div>
      )}
      {installing && <InstallDialog entry={entry} release={installing.release} onClose={() => setInstalling(null)} />}
    </li>
  );
}

/** Settings → Modules → Directory: browse the official and community directories; installs are always explicit. */
export function ModuleDirectoryView({ focus }: { focus: string | null }) {
  const queryClient = useQueryClient();
  const registry = useRegistry();
  const [q, setQ] = useState("");
  const [category, setCategory] = useState("");
  const [source, setSource] = useState<SourceFilter>("all");
  const [openId, setOpenId] = useState<string | null>(focus);
  const refresh = useMutation({
    mutationFn: modulesApi.refreshRegistry,
    onSuccess: (data: ModuleRegistry) => {
      queryClient.setQueryData(REGISTRY_KEY, data);
      void queryClient.invalidateQueries({ queryKey: ["modules", "admin"] });
      toast.success("Directories refreshed.");
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t refresh the directories.")),
  });
  const data = registry.data;
  // Opened from an installed module: bring its entry into view.
  useEffect(() => {
    if (focus && data) document.getElementById(`directory-${focus}`)?.scrollIntoView({ block: "center" });
  }, [focus, data]);
  const entries = data ? visibleEntries(data.modules, { q, category, source }) : [];
  const categories = data ? categoriesOf(data.modules) : [];
  return (
    <SettingsSection title="Module directories" description="Modules from the Sonara registry, and from the older official and community directories. Sonara never installs or updates anything by itself.">
      <div className="flex flex-wrap items-center gap-2" data-testid="module-directory">
        {data?.configured && (
          <Button size="sm" variant="outline" onClick={() => refresh.mutate()} disabled={refresh.isPending}>
            <RefreshCw aria-hidden /> {refresh.isPending ? "Refreshing…" : "Refresh"}
          </Button>
        )}
      </div>
      {registry.isPending ? (
        <Skeleton className="h-32" />
      ) : registry.isError ? (
        <ErrorState error={registry.error} title="Couldn’t load the module directories" onRetry={() => void registry.refetch()} />
      ) : !data!.configured ? (
        <>
          <NotConfigured />
          <ul className="grid gap-2">
            {data!.directories.map((d) => (
              <DirectoryCard key={d.kind} dir={d} />
            ))}
          </ul>
        </>
      ) : (
        <>
          <ul className="grid gap-2" aria-label="Directories">
            {data!.directories.map((d) => (
              <DirectoryCard key={d.kind} dir={d} />
            ))}
          </ul>
          <div className="flex flex-wrap items-end gap-2">
            <div className="relative min-w-48 flex-1">
              <Search className="pointer-events-none absolute top-1/2 left-3 size-4 -translate-y-1/2 text-muted-foreground" aria-hidden />
              <Input value={q} onChange={(e) => setQ(e.target.value)} className="pl-9" aria-label="Search modules" placeholder="Search modules" />
            </div>
            <SelectField
              className="w-48"
              aria-label="Category"
              value={category || "all"}
              onValueChange={(v) => setCategory(v === "all" ? "" : v)}
              options={[{ value: "all", label: "All categories" }, ...categories.map((c) => ({ value: c, label: humanizeCategory(c) }))]}
            />
            <SelectField
              className="w-44"
              aria-label="Source"
              value={source}
              onValueChange={(v) => setSource(v as SourceFilter)}
              options={[
                { value: "all", label: "Official and community" },
                { value: "official", label: "Official" },
                { value: "community", label: "Community" },
              ]}
            />
          </div>
          {entries.length === 0 ? (
            <p className="text-sm text-muted-foreground">{data!.modules.length === 0 ? "The directories list no modules yet." : "No module matches."}</p>
          ) : (
            <ul className="grid gap-2" data-testid="directory-entries">
              {entries.map((e) => (
                <EntryCard key={`${e.directory}:${e.id}`} entry={e} open={openId === e.id} onToggle={() => setOpenId((x) => (x === e.id ? null : e.id))} />
              ))}
            </ul>
          )}
        </>
      )}
    </SettingsSection>
  );
}
