"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { BadgeCheck, KeyRound, LayoutTemplate, Puzzle, Search } from "lucide-react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useState } from "react";
import { toast } from "sonner";
import { DemoReason } from "@/components/demo/demo-reason";
import { useModuleExtensions } from "@/components/modules/use-extensions";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage } from "@/lib/api/errors";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { useGuestDemo } from "@/lib/auth/use-demo";
import { flowApi, flowKeys } from "@/lib/flow/api";
import { canUseFlow } from "@/lib/flow/flow-access";
import type { FlowImportReview, FlowTemplate, FlowWorkflow } from "@/lib/flow/types";
import { FlowShell } from "./flow-shell";
import { IMPORT_PROMISE } from "./import-dialog";
import { ImportReview } from "./import-review";
import { noteFlowError, useNoteFlowError } from "./flow-status";

/** Filters templates by a search across name, description and tags. */
export function filterTemplates(items: FlowTemplate[], query: string): FlowTemplate[] {
  const q = query.trim().toLowerCase();
  const sorted = [...items].sort((a, b) => Number(b.source === "official") - Number(a.source === "official") || a.name.localeCompare(b.name));
  if (!q) return sorted;
  return sorted.filter((t) => [t.name, t.description ?? "", ...t.tags].some((text) => text.toLowerCase().includes(q)));
}

function TemplateCard({ template, enabledModules, onUse, using }: { template: FlowTemplate; enabledModules: Set<string> | null; onUse: () => void; using: boolean }) {
  const user = useCurrentUser();
  const demo = useGuestDemo();
  const admin = hasPermission(user, "system.manage");
  const missingPermissions = template.requires.permissions.filter((p) => !user.permissions.includes(p));
  const missingModules = enabledModules ? template.requires.modules.filter((m) => !enabledModules.has(m.id)) : [];
  const canCreate = canUseFlow(user);
  return (
    <li className="grid min-w-0 content-start gap-3 rounded-2xl border bg-card p-4" data-testid="flow-template" data-template-id={template.id}>
      <div className="grid gap-1">
        <p className="font-medium">{template.name}</p>
        <div className="flex flex-wrap items-center gap-1.5">
          <ToneBadge tone={template.source === "official" ? "good" : "neutral"}>{template.source === "official" ? "Official" : "Registry"}</ToneBadge>
          {template.signed && (
            <span className="inline-flex items-center gap-1 rounded-full border border-success/40 bg-success/10 px-2 py-px text-xs font-medium" title="Signed with the Sonara project’s key">
              <BadgeCheck className="size-3" aria-hidden /> Signed
            </span>
          )}
          {template.tags.map((tag) => (
            <span key={tag} className="rounded-full bg-muted px-2 py-px text-xs text-muted-foreground">
              {tag}
            </span>
          ))}
        </div>
      </div>
      {template.description && <p className="text-sm text-pretty text-muted-foreground">{template.description}</p>}
      {template.requires.permissions.length > 0 && (
        <div className="grid gap-1 text-xs">
          <p className="flex items-center gap-1.5 font-medium">
            <KeyRound className="size-3.5 text-muted-foreground" aria-hidden /> Uses these permissions
          </p>
          <p className="font-mono text-muted-foreground">{template.requires.permissions.join(", ")}</p>
          {missingPermissions.length > 0 && (
            <p className="text-pretty text-[color-mix(in_oklab,var(--warning)_80%,black)] dark:text-warning" data-testid="template-missing-permissions">
              Your role doesn’t have {missingPermissions.join(", ")}: steps that need {missingPermissions.length === 1 ? "it" : "them"} would fail.
            </p>
          )}
        </div>
      )}
      {template.requires.modules.length > 0 && (
        <div className="grid gap-1 text-xs">
          <p className="flex items-center gap-1.5 font-medium">
            <Puzzle className="size-3.5 text-muted-foreground" aria-hidden /> Needs modules
          </p>
          <ul className="grid gap-0.5 font-mono text-muted-foreground">
            {template.requires.modules.map((m) => (
              <li key={m.id}>
                {m.id} {m.version}
                {enabledModules && !enabledModules.has(m.id) && <span className="font-sans text-destructive"> · not installed or not enabled</span>}
              </li>
            ))}
          </ul>
          {missingModules.length > 0 && (
            <p className="text-pretty" data-testid="template-missing-modules">
              Its steps from {missingModules.length === 1 ? "that module" : "those modules"} can’t run, and it can’t be published, until{" "}
              {missingModules.length === 1 ? "it’s" : "they’re"} installed and enabled.{" "}
              {admin ? (
                <Link href="/settings/modules" className="font-medium underline underline-offset-4">
                  Open modules
                </Link>
              ) : (
                "Ask an administrator."
              )}
            </p>
          )}
        </div>
      )}
      {canCreate && (
        <div className="mt-auto flex flex-wrap items-center gap-2 pt-1">
          <Button size="sm" onClick={onUse} disabled={using || Boolean(demo)} aria-label={`Use the template ${template.name}`} aria-describedby={demo ? `demo-${template.id}` : undefined}>
            <LayoutTemplate aria-hidden /> {using ? "Creating…" : "Use"}
          </Button>
          {demo && <DemoReason id={`demo-${template.id}`} />}
        </div>
      )}
    </li>
  );
}

/** After "Use": the new copy's review (the same as an import's), then open it. */
function TemplateReview({ result, onClose }: { result: (FlowWorkflow & { review: FlowImportReview }) | null; onClose: () => void }) {
  const user = useCurrentUser();
  return (
    <Dialog open={result !== null} onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-lg" data-testid="flow-template-review">
        {result && (
          <>
            <DialogHeader>
              <DialogTitle>Review “{result.name}”</DialogTitle>
              <DialogDescription>Your copy was made switched off. Here’s what to check before you turn it on.</DialogDescription>
            </DialogHeader>
            <p className="text-sm font-medium">{IMPORT_PROMISE}</p>
            <ImportReview review={result.review} graph={result.draft} user={user} />
            <DialogFooter>
              <Button variant="outline" onClick={onClose}>
                Close
              </Button>
              <Button asChild>
                <Link href={`/flow/${result.id}`} onClick={onClose}>
                  Open to review
                </Link>
              </Button>
            </DialogFooter>
          </>
        )}
      </DialogContent>
    </Dialog>
  );
}

function Gallery() {
  // `?q=`: pages elsewhere lead to the templates about them
  const [query, setQuery] = useState(useSearchParams().get("q") ?? "");
  const [created, setCreated] = useState<(FlowWorkflow & { review: FlowImportReview }) | null>(null);
  const queryClient = useQueryClient();
  const templates = useQuery({ queryKey: flowKeys.templates, queryFn: flowApi.templates, staleTime: 5 * 60_000 });
  useNoteFlowError(templates.error);
  // Every enabled module, from the same list the rest of the app reads.
  const extensions = useModuleExtensions();
  const enabledModules = extensions.data ? new Set(extensions.data.items.map((e) => e.module.id)) : null;
  const use = useMutation({
    mutationFn: (t: FlowTemplate) => flowApi.useTemplate(t.id),
    onSuccess: (workflow) => {
      toast.success(`Created “${workflow.name}”. It’s off until you publish and enable it.`);
      setCreated(workflow);
      void queryClient.invalidateQueries({ queryKey: flowKeys.lists });
    },
    onError: (error) => {
      noteFlowError(error);
      toast.error(errorMessage(error, "Couldn’t create a workflow from the template."));
    },
  });
  const items = filterTemplates(templates.data?.items ?? [], query);
  return (
    <div className="grid min-w-0 gap-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <p className="max-w-2xl text-sm text-muted-foreground">
          Ready-made workflows from the Sonara project and the registry. Using one makes your own copy, switched off: look it over, fill in what it asks for, then
          publish and enable it.
        </p>
        <div className="relative">
          <Search className="pointer-events-none absolute top-1/2 left-2.5 size-4 -translate-y-1/2 text-muted-foreground" aria-hidden />
          <Input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Search templates" aria-label="Search templates" className="w-56 pl-8" type="search" />
        </div>
      </div>
      {templates.isPending ? (
        <ListSkeleton rows={3} />
      ) : templates.isError ? (
        <ErrorState error={templates.error} title="Couldn’t load templates" onRetry={() => void templates.refetch()} />
      ) : items.length === 0 ? (
        <EmptyState
          icon={LayoutTemplate}
          title={query.trim() ? `No templates match “${query.trim()}”` : "No workflow templates available"}
          description={
            query.trim()
              ? "Try another word or tag."
              : templates.data?.configured === false
                ? "Templates come from the Sonara registry, and this server doesn’t read one: an administrator turns it on in Settings → Modules → Directory."
                : "Templates come from the Sonara project and the registry this server uses. None are available right now."
          }
        />
      ) : (
        <ul className="grid gap-3 sm:grid-cols-2" aria-label="Workflow templates" data-testid="flow-templates">
          {items.map((t) => (
            <TemplateCard key={t.id} template={t} enabledModules={enabledModules} using={use.isPending && use.variables?.id === t.id} onUse={() => use.mutate(t)} />
          ))}
        </ul>
      )}
      <TemplateReview result={created} onClose={() => setCreated(null)} />
    </div>
  );
}

/** `/flow/templates`: start a workflow from a template. */
export function FlowTemplatesPage() {
  return (
    <FlowShell title="Workflow templates" description="Start from a workflow someone already built." testId="flow-templates-page">
      <Gallery />
    </FlowShell>
  );
}
