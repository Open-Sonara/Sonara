"use client";

import { useQuery } from "@tanstack/react-query";
import { Workflow } from "lucide-react";
import type { MenuKit } from "@/components/library/menu-kit";
import { useAuth } from "@/lib/auth/auth-provider";
import { flowApi, flowKeys } from "@/lib/flow/api";
import { canUseFlow, showRunSubmenu } from "@/lib/flow/flow-access";
import type { FlowManualEntity } from "@/lib/flow/types";
import { useRunWorkflow } from "./use-run-workflow";

/** The manual workflows you can run on a kind of item (cached per kind; the menus share it). */
export function useManualWorkflows(entityType: FlowManualEntity) {
  const { user } = useAuth();
  return useQuery({
    queryKey: flowKeys.manual(entityType),
    queryFn: () => flowApi.manual(entityType),
    enabled: canUseFlow(user),
    staleTime: 60_000,
    retry: false,
  });
}

/**
 * "Run workflow ▸" for track, album, artist and playlist menus: the manual workflows that take this kind of item.
 * Hidden without `flow.use`, and when there's none to run.
 */
export function FlowRunItems({ kit, entityType, entityId, separator = true }: { kit: MenuKit; entityType: FlowManualEntity; entityId: string; separator?: boolean }) {
  const { user } = useAuth();
  const manual = useManualWorkflows(entityType);
  const run = useRunWorkflow();
  const items = manual.data?.items;
  if (!showRunSubmenu(user, items) || !items) return null;
  return (
    <>
      {separator && <kit.Separator />}
      <kit.Sub>
        <kit.SubTrigger>
          <Workflow aria-hidden /> Run workflow
        </kit.SubTrigger>
        <kit.SubContent className="max-h-80 w-60 overflow-y-auto">
          {items.map((w) => (
            <kit.Item key={w.id} disabled={run.isPending} onSelect={() => run.mutate({ id: w.id, name: w.name, body: { entity_type: entityType, entity_id: entityId } })}>
              <span className="min-w-0 truncate">{w.name}</span>
            </kit.Item>
          ))}
        </kit.SubContent>
      </kit.Sub>
    </>
  );
}
