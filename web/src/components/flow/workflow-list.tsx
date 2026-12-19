"use client";

import { useQuery } from "@tanstack/react-query";
import { ChevronDown, FileUp, LayoutTemplate, ListChecks, Plus, Search, Spline, Workflow } from "lucide-react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useState } from "react";
import { DemoReason } from "@/components/demo/demo-reason";
import { InsightsLink } from "@/components/insights/insights-link";
import { Button } from "@/components/ui/button";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { Input } from "@/components/ui/input";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { useGuestDemo } from "@/lib/auth/use-demo";
import { flowApi, flowKeys } from "@/lib/flow/api";
import { canManageFlow, canUseFlow, flowListTabs, listTabQuery, parseListTab, type FlowListTab } from "@/lib/flow/flow-access";
import { executionPollInterval } from "@/lib/flow/run-states";
import { useDebouncedValue } from "@/lib/utils/use-debounced-value";
import { FlowShell } from "./flow-shell";
import { useNoteFlowError } from "./flow-status";
import { FlowImportDialog } from "./import-dialog";
import { WorkflowRow } from "./workflow-row";

const TAB_LABELS: Record<FlowListTab, string> = { personal: "Mine", shared: "Shared with me", system: "System", all: "Everyone’s" };

/** Where the editor builder's create page starts; system workflows are made from the System tab. */
function newHref(mode: "rules" | "canvas", tab: FlowListTab): string {
  return `/flow/new?mode=${mode}${tab === "system" ? "&scope=system" : ""}`;
}

/** `testId` tells the empty list's copy of the menu apart from the one in the header. */
function NewWorkflowMenu({ tab, onImport, testId = "flow-new" }: { tab: FlowListTab; onImport: () => void; testId?: string }) {
  const user = useCurrentUser();
  const demo = useGuestDemo();
  const allowed = tab === "system" ? canManageFlow(user) : canUseFlow(user) && tab !== "all";
  if (!allowed) return null;
  if (demo) {
    return (
      <span className="inline-flex flex-wrap items-center gap-2">
        <Button disabled aria-describedby="flow-new-demo">
          <Plus aria-hidden /> New workflow
        </Button>
        <DemoReason id="flow-new-demo" />
      </span>
    );
  }
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button data-testid={testId}>
          <Plus aria-hidden /> New {tab === "system" ? "system workflow" : "workflow"} <ChevronDown aria-hidden />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="w-72">
        <DropdownMenuItem asChild>
          <Link href={newHref("rules", tab)} className="items-start">
            <ListChecks aria-hidden className="mt-0.5" />
            <span className="grid gap-0.5">
              <span>Rule builder</span>
              <span className="text-xs text-muted-foreground">When this happens, if these are true, do that.</span>
            </span>
          </Link>
        </DropdownMenuItem>
        <DropdownMenuItem asChild>
          <Link href={newHref("canvas", tab)} className="items-start">
            <Spline aria-hidden className="mt-0.5" />
            <span className="grid gap-0.5">
              <span>Blank canvas</span>
              <span className="text-xs text-muted-foreground">Connect steps freely, with branches, loops and approvals.</span>
            </span>
          </Link>
        </DropdownMenuItem>
        <DropdownMenuSeparator />
        <DropdownMenuItem asChild>
          <Link href="/flow/templates">
            <LayoutTemplate aria-hidden /> From a template
          </Link>
        </DropdownMenuItem>
        <DropdownMenuItem onSelect={onImport}>
          <FileUp aria-hidden /> Import a file…
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

/** The empty list: what Flow is, in plain words, and how to start. */
function NoWorkflows({ tab, query, onImport }: { tab: FlowListTab; query: string; onImport: () => void }) {
  const user = useCurrentUser();
  if (query) return <EmptyState icon={Search} title={`No workflows match “${query}”`} description="Try another word from the name or description." />;
  if (tab === "shared") return <EmptyState icon={Workflow} title="Nothing shared with you yet" description="When someone shares a workflow with you, it shows here. It keeps acting with its owner’s permissions." />;
  if (tab === "all") return <EmptyState icon={Workflow} title="No workflows on this server yet" description="Everyone’s workflows show here: personal, shared and system ones." />;
  if (tab === "system")
    return (
      <EmptyState
        icon={Workflow}
        title="No system workflows yet"
        description="System workflows act for the server itself rather than for one person: scheduled library scans, backups, the download queue, storage alerts."
        action={<NewWorkflowMenu tab={tab} onImport={onImport} testId="flow-new-empty" />}
      />
    );
  return (
    <EmptyState
      icon={Workflow}
      title="Automate Sonara with workflows"
      description={
        <div className="grid gap-2 text-pretty">
          <p>
            A workflow does things for you when something happens: a track is imported, a download finishes, you like a song, a schedule comes round, or you
            start it from a track’s menu. It can check conditions, branch, wait, and ask someone to approve before acting.
          </p>
          <p>It acts with your permissions only. Nothing runs until you publish it and turn it on, and you can test it first without changing anything.</p>
        </div>
      }
      action={
        canUseFlow(user) ? (
          <div className="flex flex-wrap justify-center gap-2">
            <NewWorkflowMenu tab={tab} onImport={onImport} testId="flow-new-empty" />
            <Button variant="outline" asChild>
              <Link href="/flow/templates">
                <LayoutTemplate aria-hidden /> Browse templates
              </Link>
            </Button>
          </div>
        ) : undefined
      }
    />
  );
}

function WorkflowList() {
  const user = useCurrentUser();
  const params = useSearchParams();
  const router = useRouter();
  const tabs = flowListTabs(user);
  const tab = parseListTab(params.get("tab"), tabs);
  const [query, setQuery] = useState("");
  const q = useDebouncedValue(query.trim(), 300);
  const [importing, setImporting] = useState(false);
  const { scope, keep } = listTabQuery(tab, user.id);
  const list = useQuery({
    queryKey: flowKeys.list(tab, q),
    queryFn: () => flowApi.list({ scope, q }),
    // Refresh while a run that the rows show is still going.
    refetchInterval: (query) => executionPollInterval((query.state.data?.items ?? []).flatMap((w) => (w.last_execution ? [w.last_execution.state] : [])), 10_000),
  });
  useNoteFlowError(list.error);
  const items = (list.data?.items ?? []).filter(keep);
  return (
    // The list is the selected tab's panel, so the tabs point at something (aria-controls).
    <Tabs value={tab} onValueChange={(v) => router.replace(v === tabs[0] ? "/flow" : `/flow?tab=${v}`, { scroll: false })} className="grid min-w-0 gap-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        {tabs.length > 1 && (
          <TabsList aria-label="Whose workflows">
            {tabs.map((t) => (
              <TabsTrigger key={t} value={t} data-testid={`flow-tab-${t}`}>
                {TAB_LABELS[t]}
              </TabsTrigger>
            ))}
          </TabsList>
        )}
        <div className="flex flex-wrap items-center gap-2">
          <div className="relative">
            <Search className="pointer-events-none absolute top-1/2 left-2.5 size-4 -translate-y-1/2 text-muted-foreground" aria-hidden />
            <Input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Search workflows" aria-label="Search workflows" className="w-56 pl-8" type="search" />
          </div>
          <NewWorkflowMenu tab={tab} onImport={() => setImporting(true)} />
        </div>
      </div>
      <TabsContent value={tab} className="min-w-0 text-base">
        {list.isPending ? (
          <ListSkeleton rows={4} />
        ) : list.isError ? (
          <ErrorState error={list.error} title="Couldn’t load workflows" onRetry={() => void list.refetch()} />
        ) : items.length === 0 ? (
          <NoWorkflows tab={tab} query={q} onImport={() => setImporting(true)} />
        ) : (
          <ul className="divide-y rounded-2xl border bg-card" aria-label={`${TAB_LABELS[tab]} workflows`} data-testid="workflow-list">
            {items.map((w) => (
              <WorkflowRow key={w.id} workflow={w} showOwner={tab !== "personal"} showScope={tab === "personal" || tab === "all"} />
            ))}
          </ul>
        )}
      </TabsContent>
      <FlowImportDialog open={importing} onOpenChange={setImporting} />
    </Tabs>
  );
}

/** `/flow`: your workflows, the ones shared with you, and (for people who manage Flow) the system's. */
export function FlowWorkflowsPage() {
  return (
    <FlowShell
      title="Flow"
      description="Workflows that act for you when something happens in Sonara, on a schedule, or when you start them."
      actions={<InsightsLink page="automation" size="default" />}
      testId="flow-page"
    >
      <WorkflowList />
    </FlowShell>
  );
}
