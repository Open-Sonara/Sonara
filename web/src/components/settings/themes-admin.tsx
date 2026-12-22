"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, BookOpen, ChevronDown, Download, ExternalLink, FileJson, ShieldCheck, Trash2, Upload } from "lucide-react";
import Link from "next/link";
import { useRef, useState } from "react";
import { toast } from "sonner";
import { THEMES_KEY } from "@/components/layout/theme-bridge";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { CopyButton } from "@/components/ui/copy-button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Label } from "@/components/ui/label";
import { Skeleton } from "@/components/ui/skeleton";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";
import { ToneBadge } from "@/components/ui/tone-badge";
import { RevisionsLink } from "@/components/vault/recovery/revisions-link";
import { registryApi, themesApi } from "@/lib/api/endpoints";
import { errorMessage, isApiError } from "@/lib/api/errors";
import type { ContrastReport, RegistryTheme, RegistryThemeInstall, Theme, ThemeCheckResult, ThemeComponents, ThemeRequirement } from "@/lib/api/types";
import { compatibilityText, PROJECT_REGISTRY, reviewBadge, safeLink, sourceBadge } from "@/lib/modules/directory";
import { canInstallRequirements, componentsSummary, moduleResultText, requirementBadge, requirementHref, unmetRequirements } from "@/lib/registry/theme-admin";
import { checkText, swatchColors, themeModesLabel, themeProblems } from "@/lib/theme/themes";
import { ThemeVisualizer } from "@/components/visualizer/theme/theme-visualizer";
import { cn } from "@/lib/utils";
import { formatDate } from "@/lib/utils/format";
import { PageIntro, SettingsSection } from "./settings-section";
import { ThemeSwatch } from "./theme-chooser";

export const REGISTRY_CATALOG_KEY = ["registry", "catalog"] as const;
export const THEMES_DOCS = "https://github.com/Open-Sonara/Sonara-Docs/blob/main/THEMES.md";

export function useRegistryCatalog() {
  return useQuery({ queryKey: REGISTRY_CATALOG_KEY, queryFn: registryApi.catalog, staleTime: 60_000 });
}

/** Each mode's contrast checks: passing pairs, failing pairs and warnings. */
export function ContrastReportView({ contrast }: { contrast: Partial<Record<"dark" | "light", ContrastReport>> }) {
  const modes = (["dark", "light"] as const).filter((m) => contrast[m]);
  return (
    <div className="grid gap-3" data-testid="contrast-report">
      {modes.map((mode) => {
        const report = contrast[mode]!;
        return (
          <section key={mode} className="grid gap-1.5" aria-label={`${mode === "dark" ? "Dark" : "Light"} colors`}>
            <p className="flex items-center gap-2 text-sm font-medium">
              {mode === "dark" ? "Dark colors" : "Light colors"}
              <ToneBadge tone={report.ok ? "good" : "bad"}>{report.ok ? "Readable" : "Fails contrast"}</ToneBadge>
            </p>
            <ul className="grid gap-0.5 text-xs">
              {report.checks.map((c) => (
                <li key={`${c.foreground}-${c.background}`} className={cn("flex items-baseline gap-2", c.ok ? "text-muted-foreground" : "text-destructive")}>
                  <span aria-hidden>{c.ok ? "✓" : "✗"}</span>
                  <span>{checkText(c)}</span>
                </li>
              ))}
            </ul>
            {report.warnings.map((w) => (
              <p key={w} className="text-xs text-warning text-pretty">
                {w}
              </p>
            ))}
          </section>
        );
      })}
    </div>
  );
}

/** What a theme changes from Sonara's own look ("Seek bar: mirrored"), or a note that it's colors only. */
function PartsSummary({ components, defaults, quiet = false }: { components: Partial<ThemeComponents> | undefined; defaults: ThemeComponents | undefined; quiet?: boolean }) {
  if (!components || !defaults) return null;
  const parts = componentsSummary(components, defaults);
  if (quiet && parts.length === 0) return null;
  return (
    <div className="grid gap-1" data-testid="theme-parts">
      <p className="text-xs font-medium text-muted-foreground">Parts it changes</p>
      {parts.length === 0 ? (
        <p className="text-sm text-muted-foreground">None: every part keeps Sonara’s own look; it changes colors, radius and font.</p>
      ) : (
        <ul className="flex flex-wrap gap-x-3 gap-y-1 text-sm">
          {parts.map((p) => (
            <li key={p.part}>
              <span className="font-medium">{p.label}:</span> {p.text}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

/** The modules a theme uses, with their status here and a link to each (its page, or the directory). */
function ThemeRequirements({ theme, requires }: { theme: Pick<Theme, "name">; requires: ThemeRequirement[] }) {
  if (requires.length === 0) return null;
  const unmet = unmetRequirements(requires);
  return (
    <div className="grid gap-1.5" data-testid="theme-requires">
      <p className="text-xs font-medium text-muted-foreground">Modules it uses</p>
      <ul className="grid gap-1">
        {requires.map((r) => {
          const badge = requirementBadge(r);
          return (
            <li key={r.id} className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1 text-sm" data-testid="theme-requirement" data-status={r.status}>
              <Link href={requirementHref(r)} className="min-w-0 font-medium text-brand-text underline-offset-4 hover:underline">
                {r.name ?? r.id}
              </Link>
              {r.version && <span className="text-xs text-muted-foreground">{r.version}</span>}
              <ToneBadge tone={badge.tone}>{badge.label}</ToneBadge>
              {r.minimum_version && r.status !== "outdated" && <span className="text-xs text-muted-foreground">needs {r.minimum_version} or newer</span>}
            </li>
          );
        })}
      </ul>
      {unmet.length > 0 && (
        <p role="status" className="flex items-start gap-2 text-xs text-warning text-pretty" data-testid="theme-requires-warning">
          <AlertTriangle className="mt-0.5 size-3.5 shrink-0" aria-hidden />
          {theme.name} uses {unmet.length === 1 ? "a module that isn’t" : `${unmet.length} modules that aren’t`} enabled here. The parts that use {unmet.length === 1 ? "it" : "them"} show Sonara’s built-in look until {unmet.length === 1 ? "it’s" : "they’re"}{" "}
          installed and enabled.
        </p>
      )}
    </div>
  );
}

function InstalledTheme({ theme, defaults }: { theme: Theme; defaults: ThemeComponents | undefined }) {
  const queryClient = useQueryClient();
  const [open, setOpen] = useState(false);
  const [removing, setRemoving] = useState(false);
  const refresh = () => {
    void queryClient.invalidateQueries({ queryKey: THEMES_KEY });
    void queryClient.invalidateQueries({ queryKey: REGISTRY_CATALOG_KEY });
  };
  const toggle = useMutation({
    mutationFn: (enabled: boolean) => themesApi.setEnabled(theme.id, enabled),
    onSuccess: (t) => {
      toast.success(t.enabled ? `${t.name} can be chosen again.` : `${t.name} is switched off; people using it see Sonara’s colors.`);
      refresh();
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t change that.")),
  });
  const colors = swatchColors(theme.modes, "dark");
  const failing = Object.values(theme.contrast).some((r) => r && !r.ok);
  const warnings = Object.values(theme.contrast).reduce((n, r) => n + (r?.warnings.length ?? 0), 0);
  const requires = theme.requires ?? [];
  const unmet = unmetRequirements(requires);
  return (
    <li className={cn("grid min-w-0 gap-3 rounded-xl border bg-background/40 p-3", !theme.enabled && "border-dashed")} data-testid="installed-theme" data-theme-id={theme.id}>
      <div className="flex min-w-0 flex-wrap items-start gap-3">
        <div className="w-32 shrink-0">
          {theme.preview_url ? (
            // eslint-disable-next-line @next/next/no-img-element -- the theme's preview image, stored by Sonara as artwork
            <img src={theme.preview_url} alt="" aria-hidden className="h-20 w-full rounded-lg border object-cover" loading="lazy" />
          ) : (
            colors && <ThemeSwatch colors={colors} radius={theme.radius} />
          )}
        </div>
        <div className="grid min-w-0 flex-1 basis-48 gap-1">
          <p className="flex min-w-0 flex-wrap items-baseline gap-2">
            <span className="font-medium">{theme.name}</span>
            <span className="text-xs text-muted-foreground">{theme.version}</span>
            <span className="font-mono text-xs text-muted-foreground break-all">{theme.id}</span>
          </p>
          <p className="flex flex-wrap items-center gap-1.5 text-xs text-muted-foreground">
            {theme.official ? <ToneBadge tone="good">Official</ToneBadge> : <ToneBadge tone="neutral">Community</ToneBadge>}
            <span>{theme.source === "registry" ? "From the registry" : "Uploaded"}</span>
            <span>· {themeModesLabel(theme.modes)}</span>
            {theme.author && <span>· by {theme.author}</span>}
            {!theme.enabled && <ToneBadge tone="warning">Switched off</ToneBadge>}
            {failing && <ToneBadge tone="bad">Fails contrast</ToneBadge>}
            {!failing && warnings > 0 && <ToneBadge tone="warning">{warnings} warning{warnings === 1 ? "" : "s"}</ToneBadge>}
            {unmet.length > 0 && <ToneBadge tone="warning">Needs modules</ToneBadge>}
          </p>
          {theme.description && <p className="text-sm text-pretty">{theme.description}</p>}
        </div>
        <div className="flex items-center gap-2">
          <Label htmlFor={`theme-enabled-${theme.id}`} className="text-sm font-normal">
            {theme.enabled ? "On" : "Off"}
          </Label>
          <Switch id={`theme-enabled-${theme.id}`} checked={theme.enabled} disabled={toggle.isPending} onCheckedChange={(v) => toggle.mutate(v)} aria-label={`Offer ${theme.name}`} />
          <Button size="icon-sm" variant="ghost" className="text-destructive" aria-label={`Remove ${theme.name}`} onClick={() => setRemoving(true)}>
            <Trash2 aria-hidden />
          </Button>
        </div>
      </div>
      <PartsSummary components={theme.components} defaults={defaults} quiet />
      <ThemeVisualizer nowPlaying={theme.components?.now_playing} />
      <ThemeRequirements theme={theme} requires={requires} />
      <div className="flex flex-wrap gap-2">
        <Button size="sm" variant="ghost" aria-expanded={open} onClick={() => setOpen((v) => !v)}>
          <ChevronDown className={cn("transition-transform motion-reduce:transition-none", open && "rotate-180")} aria-hidden /> Contrast report
        </Button>
        <RevisionsLink entityType="theme" entityId={theme.id} what={theme.name} />
      </div>
      {open && <ContrastReportView contrast={theme.contrast} />}
      <ConfirmDialog
        open={removing}
        onOpenChange={setRemoving}
        title={`Remove ${theme.name}?`}
        description="It’s uninstalled from the server, and everyone who chose it goes back to Sonara’s own colors. You can install it again later."
        confirmLabel="Remove theme"
        destructive
        onConfirm={async () => {
          try {
            await themesApi.remove(theme.id);
          } catch (e) {
            toast.error(errorMessage(e, "Couldn’t remove the theme."));
            throw e;
          }
          toast.success(`${theme.name} is removed.`);
          refresh();
        }}
      />
    </li>
  );
}

/** Upload a theme.json (file or paste): checked first, with the contrast report, then installed. */
function UploadTheme() {
  const queryClient = useQueryClient();
  const file = useRef<HTMLInputElement>(null);
  const [text, setText] = useState("");
  const [parsed, setParsed] = useState<unknown>(null);
  const [checked, setChecked] = useState<ThemeCheckResult | null>(null);
  const [problems, setProblems] = useState<{ field: string; label: string; messages: string[] }[]>([]);
  const [error, setError] = useState<string | null>(null);
  const reset = () => {
    setChecked(null);
    setProblems([]);
    setError(null);
  };
  const explain = (e: unknown) => {
    if (isApiError(e) && Object.keys(e.fields).length) setProblems(themeProblems(e.fields));
    else setError(errorMessage(e, "Couldn’t read the theme."));
  };
  const check = useMutation({
    mutationFn: (theme: unknown) => themesApi.check(theme),
    onSuccess: (r) => setChecked(r),
    onError: explain,
  });
  const install = useMutation({
    mutationFn: (theme: unknown) => themesApi.install(theme),
    onSuccess: (r) => {
      toast.success(r.action === "updated" ? `${r.theme.name} is updated to ${r.theme.version}.` : `${r.theme.name} is installed. Everyone can choose it in Settings → Appearance.`);
      void queryClient.invalidateQueries({ queryKey: THEMES_KEY });
      void queryClient.invalidateQueries({ queryKey: REGISTRY_CATALOG_KEY });
      setText("");
      setParsed(null);
      reset();
      if (file.current) file.current.value = "";
    },
    onError: explain,
  });
  const run = () => {
    reset();
    let value: unknown;
    try {
      value = JSON.parse(text);
    } catch {
      setError("That isn’t valid JSON. Paste the theme.json file’s contents, or choose the file.");
      return;
    }
    setParsed(value);
    check.mutate(value);
  };
  return (
    <SettingsSection
      title="Add a theme"
      description="Upload a theme.json: colors for dark and/or light mode, a radius, a font and optional images. Every palette is checked for contrast before it can be installed."
    >
      <div className="grid gap-3" data-testid="upload-theme">
        <div className="flex flex-wrap items-center gap-2">
          <input
            ref={file}
            type="file"
            accept=".json,application/json"
            className="sr-only"
            id="theme-file"
            onChange={async (e) => {
              const f = e.target.files?.[0];
              if (!f) return;
              if (f.size > 256 * 1024) {
                setError("That file is too big for a theme.json.");
                return;
              }
              setText(await f.text());
              reset();
            }}
          />
          <Button asChild size="sm" variant="outline">
            <label htmlFor="theme-file" className="cursor-pointer">
              <FileJson aria-hidden /> Choose a theme.json
            </label>
          </Button>
          <a href={THEMES_DOCS} target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-1 text-sm text-brand-text underline-offset-4 hover:underline">
            <BookOpen className="size-3.5" aria-hidden /> The theme format <ExternalLink className="size-3" aria-hidden />
          </a>
        </div>
        <div className="grid gap-1.5">
          <Label htmlFor="theme-json">Theme JSON</Label>
          <Textarea
            id="theme-json"
            value={text}
            onChange={(e) => {
              setText(e.target.value);
              reset();
            }}
            className="min-h-40 font-mono text-xs"
            spellCheck={false}
            placeholder='{ "id": "io.github.someone.midnight", "name": "Midnight", "version": "1.0.0", "modes": { "dark": { … } } }'
          />
        </div>
        {error && (
          <p role="alert" className="text-sm text-destructive">
            {error}
          </p>
        )}
        {problems.length > 0 && (
          <div role="alert" className="grid gap-2 rounded-xl border border-destructive/40 bg-destructive/10 p-3 text-sm" data-testid="theme-problems">
            <p className="font-medium">This theme can’t be installed:</p>
            <ul className="grid gap-1">
              {problems.map((p) => (
                <li key={p.field}>
                  <span className="font-medium">{p.label}:</span> {p.messages.join("; ")}
                </li>
              ))}
            </ul>
          </div>
        )}
        {checked && (
          <div className="grid gap-3 rounded-xl border bg-background/40 p-3" data-testid="theme-check">
            <p className="flex flex-wrap items-baseline gap-2 text-sm">
              <ShieldCheck className="size-4 self-center text-success" aria-hidden />
              <span className="font-medium">{checked.name}</span>
              <span className="text-muted-foreground">
                {checked.version} · {checked.id}
              </span>
            </p>
            <ContrastReportView contrast={checked.contrast} />
          </div>
        )}
        <div className="flex flex-wrap gap-2">
          <Button type="button" variant="outline" onClick={run} disabled={!text.trim() || check.isPending}>
            {check.isPending ? "Checking…" : "Check the theme"}
          </Button>
          {checked && (
            <Button type="button" onClick={() => install.mutate(parsed)} disabled={install.isPending}>
              <Upload aria-hidden /> {install.isPending ? "Installing…" : "Install"}
            </Button>
          )}
        </div>
      </div>
    </SettingsSection>
  );
}

/** How to point Sonara at the registry, with the project's values. */
export function RegistryNotConfigured() {
  return (
    <div className="grid gap-3 text-sm" data-testid="registry-not-configured">
      <p className="font-medium">No registry is configured on this server.</p>
      <p className="text-muted-foreground text-pretty">
        The Sonara registry lists signed themes, templates and modules. An administrator turns it on in{" "}
        <Link href="/settings/modules?tab=directory" className="text-brand-text underline underline-offset-4">
          Settings → Modules → Directory
        </Link>
        , or sets these on the server:
      </p>
      <dl className="grid gap-2">
        <div className="grid gap-0.5">
          <dt className="font-mono text-xs font-medium">SONARA_REGISTRY_URL</dt>
          <dd className="flex min-w-0 flex-wrap items-center gap-2">
            <code className="min-w-0 font-mono text-xs break-all">{PROJECT_REGISTRY.url}</code>
            <CopyButton value={PROJECT_REGISTRY.url} label="Copy the registry address" className="h-7 px-2 text-xs" />
          </dd>
        </div>
        <div className="grid gap-0.5">
          <dt className="font-mono text-xs font-medium">SONARA_REGISTRY_PUBLIC_KEY and SONARA_OFFICIAL_PUBLIC_KEY</dt>
          <dd className="flex min-w-0 flex-wrap items-center gap-2">
            <code className="min-w-0 font-mono text-xs break-all">{PROJECT_REGISTRY.publicKey}</code>
            <CopyButton value={PROJECT_REGISTRY.publicKey} label="Copy the public key" className="h-7 px-2 text-xs" />
          </dd>
        </div>
      </dl>
      <p className="text-xs text-muted-foreground text-pretty">
        The first key checks the registry’s signature; the second marks entries signed by the Sonara project as Official. Nothing is ever installed by itself.
      </p>
    </div>
  );
}

/**
 * Installing a registry theme: the release is checked first (its parts, contrast and the modules it needs), then
 * installed, optionally with the modules it requires. Modules installed that way still wait for their permissions
 * to be reviewed, and still have to be enabled.
 */
function RegistryThemeDialog({ entry, version, onClose }: { entry: RegistryTheme; version: string | null; onClose: () => void }) {
  const queryClient = useQueryClient();
  const themes = useQuery({ queryKey: THEMES_KEY, queryFn: themesApi.list });
  const preview = useQuery({
    queryKey: ["registry", "theme-preview", entry.id, version],
    queryFn: () => registryApi.previewTheme(entry.id, version ?? undefined),
    retry: false,
    staleTime: 60_000,
  });
  const [withRequirements, setWithRequirements] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const [result, setResult] = useState<RegistryThemeInstall | null>(null);
  const offer = preview.data ? canInstallRequirements(preview.data) : false;
  const install = useMutation({
    mutationFn: () => registryApi.installTheme(entry.id, { ...(version ? { version } : {}), ...(offer && withRequirements ? { with_requirements: true } : {}) }),
    onSuccess: (r) => {
      setProblem(null);
      toast.success(r.action === "updated" ? `${r.theme.name} is updated to ${r.theme.version}.` : `${r.theme.name} is installed. Everyone can choose it in Settings → Appearance.`);
      void queryClient.invalidateQueries({ queryKey: THEMES_KEY });
      void queryClient.invalidateQueries({ queryKey: REGISTRY_CATALOG_KEY });
      if (r.modules && r.modules.length > 0) {
        void queryClient.invalidateQueries({ queryKey: ["modules"] });
        setResult(r);
      } else onClose();
    },
    onError: (e) => setProblem(isApiError(e) && Object.keys(e.fields).length ? themeProblems(e.fields).map((p) => `${p.label}: ${p.messages.join("; ")}`).join(" ") : errorMessage(e, "Couldn’t install the theme.")),
  });
  const target = version ?? entry.latest_compatible ?? entry.latest;
  const updating = Boolean(entry.installed_version);
  const requires = preview.data?.requires ?? [];
  const unmet = unmetRequirements(requires);
  return (
    <Dialog open onOpenChange={(o) => !o && !install.isPending && onClose()}>
      <DialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-lg" data-testid="registry-theme-dialog">
        <DialogHeader>
          <DialogTitle>
            {result ? `${result.theme.name} is installed` : `${updating ? "Update" : "Install"} ${entry.name}${target ? ` ${target}` : ""}?`}
          </DialogTitle>
          <DialogDescription>
            {result
              ? "The modules it needs are registered switched off. Review their permissions and enable them, and the theme’s parts that use them appear."
              : `Sonara downloads the release, checks its checksum${entry.official ? " and signature" : ""} and installs it. Nobody’s look changes until they choose it.`}
          </DialogDescription>
        </DialogHeader>
        {result ? (
          <ul className="grid gap-2" data-testid="registry-theme-modules">
            {(result.modules ?? []).map((m) => {
              const outcome = moduleResultText(m);
              const name = requires.find((r) => r.id === m.id)?.name ?? m.id;
              const review = m.needs_review ?? [];
              return (
                <li key={m.id} className="grid min-w-0 gap-1 rounded-xl border bg-background/40 p-3 text-sm" data-testid="registry-theme-module" data-action={m.action}>
                  <p className="flex min-w-0 flex-wrap items-center gap-2">
                    <span className="font-medium break-words">{name}</span>
                    <ToneBadge tone={outcome.tone}>{outcome.text}</ToneBadge>
                  </p>
                  {review.length > 0 ? (
                    <Link href={`/settings/modules/${encodeURIComponent(m.id)}`} className="w-fit text-sm font-medium text-brand-text underline-offset-4 hover:underline">
                      Review {review.length === 1 ? "its permission" : `its ${review.length} permissions`} ({review.join(", ")}), then enable it
                    </Link>
                  ) : m.action !== "not_in_registry" && m.status !== "enabled" ? (
                    <Link href={`/settings/modules/${encodeURIComponent(m.id)}`} className="w-fit text-sm font-medium text-brand-text underline-offset-4 hover:underline">
                      Enable it
                    </Link>
                  ) : null}
                </li>
              );
            })}
          </ul>
        ) : preview.isPending ? (
          <Skeleton className="h-40" />
        ) : preview.isError ? (
          <p role="alert" className="text-sm text-destructive" data-testid="registry-theme-preview-problem">
            Couldn’t check this release first: {errorMessage(preview.error, "the registry didn’t answer.")}
          </p>
        ) : (
          <div className="grid gap-4" data-testid="registry-theme-preview">
            <PartsSummary components={preview.data.components} defaults={themes.data?.defaults} />
            <ThemeVisualizer nowPlaying={preview.data.components?.now_playing} />
            <ContrastReportView contrast={preview.data.contrast} />
            {requires.length > 0 && (
              <section className="grid gap-2" aria-labelledby="theme-preview-requires">
                <h3 id="theme-preview-requires" className="text-sm font-semibold">
                  Modules it uses
                </h3>
                <ul className="grid gap-1.5">
                  {requires.map((r) => {
                    const badge = requirementBadge(r);
                    return (
                      <li key={r.id} className="grid min-w-0 gap-0.5 text-sm" data-testid="theme-preview-requirement" data-status={r.status}>
                        <p className="flex min-w-0 flex-wrap items-center gap-2">
                          <span className="font-medium break-words">{r.name ?? r.id}</span>
                          <ToneBadge tone={badge.tone}>{badge.label}</ToneBadge>
                          {r.in_registry ? <ToneBadge tone={r.official ? "good" : "neutral"}>{r.official ? "Official" : "Community"}</ToneBadge> : <ToneBadge tone="bad">Not in the registry</ToneBadge>}
                        </p>
                        <p className="text-xs text-muted-foreground">
                          {[
                            r.installed_version && `installed ${r.installed_version}`,
                            r.minimum_version && `needs ${r.minimum_version} or newer`,
                            r.in_registry && r.registry_version && `the registry offers ${r.registry_version}`,
                            r.id,
                          ]
                            .filter(Boolean)
                            .join(" · ")}
                        </p>
                      </li>
                    );
                  })}
                </ul>
                {offer && (
                  <div className="flex items-start gap-2">
                    <Checkbox id={`with-requirements-${entry.id}`} checked={withRequirements} onCheckedChange={(v) => setWithRequirements(v === true)} className="mt-0.5" />
                    <Label htmlFor={`with-requirements-${entry.id}`} className="grid gap-0.5 font-normal">
                      <span>Also install the required modules</span>
                      <span className="text-xs text-muted-foreground">From the registry, switched off: you review each module’s permissions and enable it yourself.</span>
                    </Label>
                  </div>
                )}
                {unmet.length > 0 && !(offer && withRequirements) && (
                  <p role="status" className="flex items-start gap-2 text-xs text-warning text-pretty">
                    <AlertTriangle className="mt-0.5 size-3.5 shrink-0" aria-hidden /> Until {unmet.length === 1 ? "this module is" : "these modules are"} installed and enabled, the parts that use {unmet.length === 1 ? "it" : "them"} show Sonara’s built-in look.
                  </p>
                )}
              </section>
            )}
          </div>
        )}
        {problem && (
          <p role="alert" className="text-sm text-destructive" data-testid="registry-theme-problem">
            {problem}
          </p>
        )}
        <DialogFooter>
          {result ? (
            <Button onClick={onClose}>Done</Button>
          ) : (
            <>
              <Button variant="outline" onClick={onClose} disabled={install.isPending}>
                Cancel
              </Button>
              <Button onClick={() => install.mutate()} disabled={install.isPending || preview.isPending} data-testid="registry-theme-confirm">
                <Download aria-hidden /> {install.isPending ? "Installing…" : updating ? "Update" : "Install"}
              </Button>
            </>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function RegistryThemeRow({ entry }: { entry: RegistryTheme }) {
  const [open, setOpen] = useState(false);
  const [installing, setInstalling] = useState<{ version: string | null } | null>(null);
  const source = sourceBadge({ official: entry.official, directory: entry.directory === "official" ? "official" : "community" });
  const review = reviewBadge(entry.security_review);
  const incompatible = compatibilityText(entry);
  const upToDate = Boolean(entry.installed_version) && !entry.update_available;
  return (
    <li className="grid min-w-0 gap-2 rounded-xl border bg-background/40 p-3" data-testid="registry-theme" data-theme-id={entry.id}>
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
            <Button size="sm" onClick={() => setInstalling({ version: null })} data-testid="registry-theme-install">
              <Download aria-hidden /> {entry.update_available ? `Update to ${entry.update_available}` : "Install"}
            </Button>
          )}
          <Button size="sm" variant="ghost" aria-expanded={open} onClick={() => setOpen((v) => !v)}>
            <ChevronDown className={cn("transition-transform motion-reduce:transition-none", open && "rotate-180")} aria-hidden /> Releases
          </Button>
        </div>
      </div>
      {entry.description && <p className="text-sm text-pretty">{entry.description}</p>}
      <div className="flex flex-wrap items-center gap-1.5">
        <ToneBadge tone={source.tone}>{source.label}</ToneBadge>
        <ToneBadge tone={review.tone}>{review.label}</ToneBadge>
        {entry.installed_version && <ToneBadge tone="neutral">Installed {entry.installed_version}</ToneBadge>}
        {entry.update_available && <ToneBadge tone="warning">Update available: {entry.update_available}</ToneBadge>}
      </div>
      {incompatible && <p className="text-xs text-destructive">{incompatible}</p>}
      {safeLink(entry.repository) && (
        <a href={safeLink(entry.repository)!} target="_blank" rel="noopener noreferrer" className="inline-flex w-fit items-center gap-1 text-xs text-brand-text underline-offset-4 hover:underline">
          Repository <ExternalLink className="size-3" aria-hidden />
        </a>
      )}
      {open && (
        <ol className="grid gap-1.5" aria-label={`Releases of ${entry.name}`}>
          {entry.releases.map((r) => {
            const installed = entry.installed_version === r.version;
            return (
              <li key={r.version} className="flex min-w-0 flex-wrap items-center gap-2 rounded-lg border bg-background/40 p-2 text-sm">
                <span className="font-medium">{r.version}</span>
                {r.released_at && <span className="text-xs text-muted-foreground">{formatDate(r.released_at)}</span>}
                {installed && <ToneBadge tone="good">Installed</ToneBadge>}
                {r.problems.length > 0 && <span className="text-xs text-destructive">{r.problems.join(" ")}</span>}
                {!installed && (
                  <Button size="sm" variant="outline" className="ml-auto" disabled={r.problems.length > 0} onClick={() => setInstalling({ version: r.version })} aria-label={`Install ${r.version} of ${entry.name}`}>
                    <Download aria-hidden /> {entry.installed_version ? "Switch to" : "Install"} {r.version}
                  </Button>
                )}
              </li>
            );
          })}
        </ol>
      )}
      {installing && <RegistryThemeDialog entry={entry} version={installing.version} onClose={() => setInstalling(null)} />}
    </li>
  );
}

function RegistryThemes() {
  const catalog = useRegistryCatalog();
  return (
    <SettingsSection title="From the Sonara registry" description="Signed themes published by the Sonara project and the community. Installing one offers it to everyone; nothing changes for anyone until they choose it.">
      {catalog.isPending ? (
        <Skeleton className="h-28" />
      ) : catalog.isError ? (
        <ErrorState error={catalog.error} title="Couldn’t load the registry" onRetry={() => void catalog.refetch()} />
      ) : !catalog.data.configured ? (
        <RegistryNotConfigured />
      ) : catalog.data.themes.length === 0 ? (
        <p className="text-sm text-muted-foreground">The registry lists no themes yet.</p>
      ) : (
        <ul className="grid gap-2" data-testid="registry-themes">
          {[...catalog.data.themes]
            .sort((a, b) => Number(b.official) - Number(a.official) || a.name.localeCompare(b.name))
            .map((t) => (
              <RegistryThemeRow key={t.id} entry={t} />
            ))}
        </ul>
      )}
    </SettingsSection>
  );
}

/** Administration → Themes: installed themes, uploads and the registry. */
export function ThemesAdminPage() {
  const themes = useQuery({ queryKey: THEMES_KEY, queryFn: themesApi.list });
  const items = themes.data?.items ?? [];
  return (
    <div className="grid min-w-0 gap-6" data-testid="themes-admin">
      <PageIntro title="Themes" description="Color themes everyone can choose in Settings → Appearance. Themes are data (colors, a radius, a font, images), never code." />
      <SettingsSection title="Installed themes" description="Switched-off themes aren’t offered; people using one see Sonara’s colors until it’s back on.">
        {themes.isPending ? (
          <ListSkeleton rows={2} />
        ) : themes.isError ? (
          <ErrorState error={themes.error} title="Couldn’t load the themes" onRetry={() => void themes.refetch()} />
        ) : items.length === 0 ? (
          <EmptyState title="No themes installed" description="Install one from the registry below, or upload a theme.json." />
        ) : (
          <ul className="grid gap-2" data-testid="installed-themes">
            {items.map((t) => (
              <InstalledTheme key={t.id} theme={t} defaults={themes.data?.defaults} />
            ))}
          </ul>
        )}
      </SettingsSection>
      <RegistryThemes />
      <UploadTheme />
    </div>
  );
}
