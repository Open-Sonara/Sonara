"use client";

import Link from "next/link";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useRouter, useSearchParams } from "next/navigation";
import { ArrowLeft, ArrowRight, LayoutTemplate, ListChecks, LoaderCircle, Waypoints } from "lucide-react";
import { useMemo, useState } from "react";
import { toast } from "sonner";
import { PageIntro } from "@/components/settings/settings-section";
import { Button } from "@/components/ui/button";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { ErrorState } from "@/components/ui/states";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { errorMessage } from "@/lib/api/errors";
import { useAuth } from "@/lib/auth/auth-provider";
import { flowApi, flowKeys } from "@/lib/flow/api";
import { canManageFlow } from "@/lib/flow/flow-access";
import { createIdFactory, indexCatalog } from "@/lib/flow/editor/graph";
import { emptyRule, ruleToGraph, type RuleModel } from "@/lib/flow/editor/rule";
import { EMPTY_GRAPH, type FlowGraph, type FlowScope } from "@/lib/flow/types";
import { RuleBuilderForm, ruleProblems } from "./rule-builder";

/** `?mode=`: the list's "Rule builder" / "Blank canvas" links send `rules` / `canvas` (`rule` / `blank` work too). */
export function modeFromParam(value: string | null): "rule" | "blank" {
  return value === "canvas" || value === "blank" ? "blank" : "rule";
}

/** `?scope=system` (the System tab's links) starts a system workflow for people who may make one. */
export function scopeFromParam(value: string | null, canSystem: boolean): FlowScope {
  return value === "system" && canSystem ? "system" : "personal";
}

/** `/flow/new`: the rule builder (default), a blank canvas, or a template (the templates page). */
export function NewWorkflow() {
  const router = useRouter();
  const params = useSearchParams();
  const queryClient = useQueryClient();
  const { user } = useAuth();
  const canSystem = canManageFlow(user);
  const catalog = useQuery({ queryKey: flowKeys.catalog, queryFn: flowApi.catalog, staleTime: 5 * 60_000 });
  const index = useMemo(() => indexCatalog(catalog.data), [catalog.data]);
  const [mode, setMode] = useState<"rule" | "blank">(() => modeFromParam(params.get("mode")));
  const [name, setName] = useState("");
  const [scope, setScope] = useState<FlowScope>(() => scopeFromParam(params.get("scope"), canSystem));
  const [rule, setRule] = useState<RuleModel>(emptyRule);
  const [tried, setTried] = useState(false);
  const [busy, setBusy] = useState(false);

  const create = async (graph: FlowGraph) => {
    setBusy(true);
    try {
      const workflow = await flowApi.create({ name: name.trim(), scope, graph });
      void queryClient.invalidateQueries({ queryKey: flowKeys.lists });
      queryClient.setQueryData(flowKeys.workflow(workflow.id), workflow);
      router.push(`/flow/${workflow.id}`);
    } catch (e) {
      toast.error(errorMessage(e));
      setBusy(false);
    }
  };

  const problems = catalog.data ? ruleProblems(rule, index) : [];
  const nameMissing = name.trim() === "";
  const submitRule = () => {
    setTried(true);
    if (nameMissing || problems.length > 0) return;
    void create(ruleToGraph(rule, index, createIdFactory(new Set())));
  };
  const submitBlank = () => {
    setTried(true);
    if (nameMissing) return;
    void create(EMPTY_GRAPH);
  };

  const basics = (
    <div className="grid gap-4 sm:grid-cols-[minmax(0,2fr)_minmax(0,1fr)]">
      <FormField label="Name" error={tried && nameMissing ? "Give the workflow a name." : null}>
        {(control) => <Input {...control} value={name} onChange={(e) => setName(e.target.value)} placeholder="e.g. Add new rock tracks to Gym" maxLength={200} />}
      </FormField>
      <FormField label="Kind" hint={canSystem ? "System workflows act for the server and can manage the library." : "Personal workflows act as you."}>
        {(control) => (
          <SelectField
            {...control}
            value={scope}
            onValueChange={setScope}
            disabled={!canSystem}
            options={[{ value: "personal", label: "Personal" }, ...(canSystem ? [{ value: "system" as const, label: "System" }] : [])]}
          />
        )}
      </FormField>
    </div>
  );

  return (
    <div className="grid gap-6">
      <div className="flex items-center gap-2">
        <Button asChild size="icon-sm" variant="ghost" aria-label="All workflows">
          <Link href="/flow">
            <ArrowLeft aria-hidden />
          </Link>
        </Button>
        <PageIntro title="New workflow" description="Describe what should happen with the rule builder, or start from an empty canvas or a template." />
      </div>

      <Tabs value={mode} onValueChange={(v) => setMode(v as typeof mode)} className="gap-4">
        <div className="flex flex-wrap items-center gap-2">
          <TabsList>
            <TabsTrigger value="rule">
              <ListChecks aria-hidden /> Rule builder
            </TabsTrigger>
            <TabsTrigger value="blank">
              <Waypoints aria-hidden /> Blank canvas
            </TabsTrigger>
          </TabsList>
          <Button asChild variant="ghost" size="sm">
            <Link href="/flow/templates">
              <LayoutTemplate aria-hidden /> Start from a template <ArrowRight aria-hidden />
            </Link>
          </Button>
        </div>

        <TabsContent value="rule" className="grid gap-5">
          <p className="text-sm text-muted-foreground">When something happens, and only if it matches your conditions, run these actions in order. You can open it on the canvas later for branches and more.</p>
          {basics}
          {catalog.error ? (
            <ErrorState error={catalog.error} title="Couldn’t load the list of steps" onRetry={() => void catalog.refetch()} />
          ) : !catalog.data ? (
            <div className="grid gap-3" role="status" aria-label="Loading">
              <Skeleton className="h-32 w-full rounded-2xl" />
              <Skeleton className="h-24 w-full rounded-2xl" />
            </div>
          ) : (
            <RuleBuilderForm catalog={catalog.data} rule={rule} onChange={setRule} scope={scope} showErrors={tried} />
          )}
          {tried && problems.length > 0 && (
            <ul className="grid gap-1 text-sm text-destructive" role="alert">
              {problems.map((p) => (
                <li key={p}>{p}</li>
              ))}
            </ul>
          )}
          <div className="flex justify-end gap-2">
            <Button onClick={submitRule} disabled={busy || !catalog.data}>
              {busy && <LoaderCircle className="animate-spin" aria-hidden />}
              Create workflow
            </Button>
          </div>
        </TabsContent>

        <TabsContent value="blank" className="grid gap-5">
          <p className="text-sm text-muted-foreground">An empty canvas: add a trigger, then conditions, actions and logic, and connect them. It’s created off; publish it and turn it on when it’s ready.</p>
          {basics}
          <div className="flex justify-end">
            <Button onClick={submitBlank} disabled={busy}>
              {busy && <LoaderCircle className="animate-spin" aria-hidden />}
              Create and open the canvas
            </Button>
          </div>
        </TabsContent>
      </Tabs>
    </div>
  );
}
