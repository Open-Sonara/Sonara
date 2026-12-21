"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowRight, Check, Eye, LayoutTemplate } from "lucide-react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useState, type FormEvent } from "react";
import { toast } from "sonner";
import { DemoReason } from "@/components/demo/demo-reason";
import { PageHeader } from "@/components/layout/page-header";
import { RegistryNotConfigured, useRegistryCatalog } from "@/components/settings/themes-admin";
import { useDemoRestriction } from "@/lib/auth/use-demo";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { EmptyState, ErrorState } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { registryApi, smartPlaylistsApi, workspaceApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { RegistryTemplate, RuleGroup, TemplateApplyResult, TemplateDetail } from "@/lib/api/types";
import { reviewBadge } from "@/lib/modules/directory";
import { orderSummary, ruleSummary } from "@/lib/smart/format";
import {
  appliedLink,
  describeBlendCover,
  describeCard,
  describeVisualizerPreset,
  describeInboxRules,
  describeInsightsFile,
  describeLayout,
  describeWidget,
  parseKindFilter,
  TEMPLATE_CREATES,
  TEMPLATE_KIND_FILTERS,
  TEMPLATE_PERMISSIONS,
  templateKindLabel,
} from "@/lib/templates/templates";
import { renderTemplatePreview } from "@/lib/utils/template";
import { WORKSPACE_KEY } from "@/lib/workspace/use-workspace";

function Rows({ rows }: { rows: { label: string; value: string }[] }) {
  return (
    <dl className="grid gap-x-4 gap-y-1 text-sm sm:grid-cols-[auto_1fr]">
      {rows.map((r) => (
        <div key={r.label} className="contents">
          <dt className="text-muted-foreground">{r.label}</dt>
          <dd className="min-w-0 break-words">{r.value}</dd>
        </div>
      ))}
    </dl>
  );
}

/** What applying would create, in words. */
function ContentPreview({ detail }: { detail: TemplateDetail }) {
  const content = detail.content;
  const fields = useQuery({ queryKey: queryKeys.smartFields, queryFn: smartPlaylistsApi.fields, enabled: detail.kind === "smart_playlist", staleTime: 10 * 60_000 });
  switch (detail.kind) {
    case "layout":
      return <Rows rows={describeLayout(content)} />;
    case "smart_playlist": {
      const rules = content.rules as RuleGroup | undefined;
      return (
        <Rows
          rows={[
            { label: "Matches", value: rules && fields.data ? ruleSummary(rules, fields.data.fields) : rules ? "Loading the rules…" : "Every track" },
            { label: "Order", value: orderSummary(content as { sort?: string; sort_direction?: string; limit_tracks?: number | null; limit_minutes?: number | null }) },
            ...(content.description ? [{ label: "Description", value: String(content.description) }] : []),
          ]}
        />
      );
    }
    case "widget":
      return <Rows rows={describeWidget(content)} />;
    case "organization": {
      const template = String(content.template ?? "");
      return (
        <Rows
          rows={[
            { label: "Folder template", value: template },
            { label: "Example", value: template ? renderTemplatePreview(template) : "—" },
          ]}
        />
      );
    }
    case "inbox_rules": {
      const rules = describeInboxRules(content);
      return rules.length ? (
        <ul className="grid gap-1 text-sm">
          {rules.map((r) => (
            <li key={r}>{r}</li>
          ))}
        </ul>
      ) : (
        <p className="text-sm text-muted-foreground">No rules.</p>
      );
    }
    case "blend_artwork":
      return <Rows rows={describeBlendCover(content)} />;
    case "insights_dashboard":
    case "insights_report":
      return <Rows rows={describeInsightsFile(content)} />;
    case "insights_card":
      return <Rows rows={describeCard(content)} />;
    case "visualizer_preset":
      return <Rows rows={describeVisualizerPreset(content)} />;
    default:
      return <pre className="max-h-64 overflow-auto rounded-lg border bg-background/60 p-2 font-mono text-xs">{JSON.stringify(content, null, 2)}</pre>;
  }
}

function Applied({ result, onClose }: { result: TemplateApplyResult; onClose: () => void }) {
  const queryClient = useQueryClient();
  const link = appliedLink(result);
  const useNow = useMutation({
    mutationFn: () => workspaceApi.activateLayout(result.layout_id!),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: WORKSPACE_KEY });
      toast.success("Layout switched.");
      onClose();
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t switch to the layout.")),
  });
  return (
    <div className="grid gap-3 rounded-xl border border-success/40 bg-success/10 p-3 text-sm" role="status" data-testid="template-applied">
      <p className="flex items-start gap-2">
        <Check className="mt-0.5 size-4 shrink-0 text-success" aria-hidden /> {link.message}
      </p>
      <div className="flex flex-wrap gap-2">
        <Button asChild size="sm" variant="outline">
          <Link href={link.href} onClick={onClose}>
            {link.label} <ArrowRight aria-hidden />
          </Link>
        </Button>
        {result.kind === "layout" && result.layout_id && (
          <Button size="sm" onClick={() => useNow.mutate()} disabled={useNow.isPending}>
            {useNow.isPending ? "Switching…" : "Use it now"}
          </Button>
        )}
      </div>
    </div>
  );
}

function TemplateDialog({ entry, onClose }: { entry: RegistryTemplate; onClose: () => void }) {
  const queryClient = useQueryClient();
  const detail = useQuery({ queryKey: ["registry", "template", entry.id], queryFn: () => registryApi.template(entry.id), retry: false });
  const [name, setName] = useState("");
  const [result, setResult] = useState<TemplateApplyResult | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const shareDemo = useDemoRestriction("public_sharing");
  const apply = useMutation({
    mutationFn: () => registryApi.applyTemplate(entry.id, name.trim() ? { name: name.trim() } : {}),
    onSuccess: (r) => {
      setProblem(null);
      setResult(r);
      if (r.kind === "layout") void queryClient.invalidateQueries({ queryKey: WORKSPACE_KEY });
      if (r.kind === "smart_playlist") void queryClient.invalidateQueries({ queryKey: queryKeys.playlists });
    },
    onError: (e) => setProblem(errorMessage(e, "Couldn’t apply the template.")),
  });
  const submit = (e: FormEvent) => {
    e.preventDefault();
    apply.mutate();
  };
  const needs = TEMPLATE_PERMISSIONS[entry.kind];
  // Demo guests can't make widgets (they're public), so widget templates stay off for them.
  const widgetDemo = entry.kind === "widget" && Boolean(shareDemo);
  return (
    <Dialog open onOpenChange={(o) => !o && !apply.isPending && onClose()}>
      <DialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-lg" data-testid="template-preview">
        <DialogHeader>
          <DialogTitle>{entry.name}</DialogTitle>
          <DialogDescription>
            {templateKindLabel(entry.kind)}
            {entry.author ? ` by ${entry.author}` : ""}. {TEMPLATE_CREATES[entry.kind] ?? ""}
          </DialogDescription>
        </DialogHeader>
        {detail.isPending ? (
          <Skeleton className="h-24" />
        ) : detail.isError ? (
          <ErrorState error={detail.error} title="Couldn’t download the template" onRetry={() => void detail.refetch()} />
        ) : (
          <div className="grid gap-4">
            {detail.data.description && <p className="text-sm text-pretty">{detail.data.description}</p>}
            <section className="grid gap-2 rounded-xl border bg-background/40 p-3" aria-label="What it creates">
              <p className="text-xs font-semibold tracking-wide text-muted-foreground uppercase">What it creates</p>
              <ContentPreview detail={detail.data} />
            </section>
            <p className="text-xs text-muted-foreground">
              Version {detail.data.version} · checksum {detail.data.manifest_sha256.slice(0, 12)}… {detail.data.official ? "· signed by the Sonara project" : ""}
            </p>
            {result ? (
              <Applied result={result} onClose={onClose} />
            ) : detail.data.can_apply ? (
              <form id="apply-template" onSubmit={submit} className="grid gap-2">
                {(entry.kind === "layout" || entry.kind === "smart_playlist" || entry.kind === "widget") && (
                  <FormField label="Name" optional hint={`Defaults to “${detail.data.name}”.`}>
                    {(control) => <Input {...control} value={name} onChange={(e) => setName(e.target.value)} maxLength={100} />}
                  </FormField>
                )}
                {problem && (
                  <p role="alert" className="text-sm text-destructive">
                    {problem}
                  </p>
                )}
              </form>
            ) : (
              <p className="rounded-xl border bg-muted/40 p-3 text-sm text-muted-foreground" data-testid="template-cannot-apply">
                Your role can’t apply {templateKindLabel(entry.kind).toLowerCase()} templates{needs ? ` (it needs ${needs})` : ""}.
              </p>
            )}
          </div>
        )}
        <DialogFooter>
          <Button variant="outline" onClick={onClose} disabled={apply.isPending}>
            {result ? "Done" : "Close"}
          </Button>
          {!result && detail.data?.can_apply && (
            <span className="inline-flex flex-wrap items-center justify-end gap-x-2 gap-y-1">
              {widgetDemo && <DemoReason id="template-demo" />}
              <Button type="submit" form="apply-template" disabled={apply.isPending || widgetDemo} aria-describedby={widgetDemo ? "template-demo" : undefined}>
                {apply.isPending ? "Applying…" : "Apply"}
              </Button>
            </span>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function TemplateCard({ entry, onPreview }: { entry: RegistryTemplate; onPreview: () => void }) {
  const review = reviewBadge(entry.security_review);
  return (
    <li className="grid min-w-0 content-start gap-2 rounded-2xl border bg-card p-4" data-testid="template-card" data-template-id={entry.id}>
      <div className="flex min-w-0 flex-wrap items-start gap-2">
        <div className="grid min-w-0 flex-1 gap-0.5">
          <p className="font-medium">{entry.name}</p>
          <p className="text-xs text-muted-foreground">{[templateKindLabel(entry.kind), entry.author && `by ${entry.author}`, entry.latest && `version ${entry.latest}`].filter(Boolean).join(" · ")}</p>
        </div>
        <Button size="sm" variant="outline" onClick={onPreview} aria-label={`Preview ${entry.name}`} disabled={!entry.compatible}>
          <Eye aria-hidden /> Preview
        </Button>
      </div>
      {entry.description && <p className="text-sm text-pretty text-muted-foreground">{entry.description}</p>}
      <div className="flex flex-wrap items-center gap-1.5">
        <ToneBadge tone={entry.official ? "good" : "neutral"}>{entry.official ? "Official" : "Community"}</ToneBadge>
        <ToneBadge tone={review.tone}>{review.label}</ToneBadge>
        {!entry.compatible && <ToneBadge tone="bad">Needs a newer Sonara</ToneBadge>}
      </div>
    </li>
  );
}

/** Templates from the Sonara registry: reusable layouts, smart playlists, widgets, folder templates and Inbox rules. */
export function TemplatesBrowser() {
  const params = useSearchParams();
  const router = useRouter();
  const kind = parseKindFilter(params.get("kind"));
  const catalog = useRegistryCatalog();
  const [open, setOpen] = useState<RegistryTemplate | null>(null);
  const all = catalog.data?.templates ?? [];
  const items = [...all].filter((t) => kind === "all" || t.kind === kind).sort((a, b) => Number(b.official) - Number(a.official) || a.name.localeCompare(b.name));
  return (
    <div className="grid min-w-0 gap-5 pt-4" data-testid="templates-page">
      <PageHeader
        title="Templates"
        description="Ready-made layouts, smart playlists, widgets, folder templates and Inbox rules from the Sonara registry. Applying one copies it into your account (or the server settings); you can change it afterwards."
        className="pb-0"
      />
      {catalog.isPending ? (
        <Skeleton className="h-48" />
      ) : catalog.isError ? (
        <ErrorState error={catalog.error} title="Couldn’t load the registry" onRetry={() => void catalog.refetch()} />
      ) : !catalog.data.configured ? (
        <div className="rounded-2xl border bg-card p-5">
          <RegistryNotConfigured />
        </div>
      ) : (
        <>
          <SelectField
            className="w-56"
            aria-label="Kind"
            value={kind}
            onValueChange={(v) => router.replace(v === "all" ? "/templates" : `/templates?kind=${v}`, { scroll: false })}
            options={TEMPLATE_KIND_FILTERS}
          />
          {items.length === 0 ? (
            <EmptyState icon={LayoutTemplate} title="No templates here" description={all.length === 0 ? "The registry lists no templates yet." : "No template of this kind is listed."} />
          ) : (
            <ul className="grid gap-3 md:grid-cols-2" data-testid="template-list">
              {items.map((t) => (
                <TemplateCard key={t.id} entry={t} onPreview={() => setOpen(t)} />
              ))}
            </ul>
          )}
        </>
      )}
      {open && <TemplateDialog entry={open} onClose={() => setOpen(null)} />}
    </div>
  );
}

/** A link to the templates of one kind, for the pages they belong to (layouts, smart playlists, widgets…). */
export function TemplatesLink({ kind, children }: { kind: string; children: React.ReactNode }) {
  return (
    <Button asChild variant="outline" size="sm">
      <Link href={`/templates?kind=${encodeURIComponent(kind)}`}>
        <LayoutTemplate aria-hidden /> {children}
      </Link>
    </Button>
  );
}
