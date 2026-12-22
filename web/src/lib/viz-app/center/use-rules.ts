"use client";

/**
 * Sonara Visualizer (Phase 44), U2: what the rules page asks for and changes. Answers go under `vizKeys.rules`; every
 * change makes what a song gets (`vizKeys.picks`) stale.
 * Not desktop-synced; no `next/*` imports.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { errorMessage } from "@/lib/api/errors";
import type { UUID } from "@/lib/api/types";
import { retryViz } from "../api";
import { vizKeys } from "../keys";
import { centerApi, centerKeys } from "./api";
import type { PickMoment, RuleIn, VizRule } from "./types";

export function useRules() {
  return useQuery({ queryKey: centerKeys.rules, queryFn: centerApi.rules, staleTime: 30_000, retry: retryViz });
}

export function useRuleFields() {
  return useQuery({ queryKey: centerKeys.ruleFields, queryFn: centerApi.ruleFields, staleTime: 10 * 60_000, retry: retryViz });
}

function useRefresh() {
  const queryClient = useQueryClient();
  return () => Promise.all([queryClient.invalidateQueries({ queryKey: vizKeys.rules }), queryClient.invalidateQueries({ queryKey: vizKeys.picks })]);
}

/** A rule's answer where it is in the list. */
function put(queryClient: ReturnType<typeof useQueryClient>, rule: VizRule) {
  queryClient.setQueryData<{ items: VizRule[] }>(centerKeys.rules, (data) => (data ? { items: data.items.some((r) => r.id === rule.id) ? data.items.map((r) => (r.id === rule.id ? rule : r)) : [...data.items, rule] } : data));
}

export function useSaveRule() {
  const queryClient = useQueryClient();
  const refresh = useRefresh();
  return useMutation({
    mutationFn: ({ id, rule }: { id: UUID | null; rule: RuleIn }) => (id ? centerApi.updateRule(id, { conditions: rule.conditions, action: rule.action, ...(rule.name !== undefined ? { name: rule.name } : {}), ...(rule.enabled !== undefined ? { enabled: rule.enabled } : {}) }) : centerApi.createRule(rule)),
    onSuccess: (saved) => {
      put(queryClient, saved);
      void refresh();
    },
  });
}

/** Switches one rule on or off at once. */
export function useToggleRule() {
  const queryClient = useQueryClient();
  const refresh = useRefresh();
  return useMutation({
    mutationFn: ({ rule, enabled }: { rule: VizRule; enabled: boolean }) => centerApi.updateRule(rule.id, { enabled }),
    onMutate: ({ rule, enabled }) => put(queryClient, { ...rule, enabled }),
    onSuccess: (saved) => {
      put(queryClient, saved);
      void refresh();
    },
    onError: (error, { rule }) => {
      put(queryClient, rule);
      toast.error(errorMessage(error, "Couldn’t switch it."));
    },
  });
}

export function useDeleteRule() {
  const queryClient = useQueryClient();
  const refresh = useRefresh();
  return useMutation({
    mutationFn: (rule: VizRule) => centerApi.deleteRule(rule.id),
    onSuccess: (_, rule) => {
      queryClient.setQueryData<{ items: VizRule[] }>(centerKeys.rules, (data) => (data ? { items: data.items.filter((r) => r.id !== rule.id) } : data));
      void refresh();
      toast.success(`Deleted the rule “${rule.name}”.`);
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t delete it.")),
  });
}

/** The new order, shown at once; the server's answer replaces it. */
export function useOrderRules() {
  const queryClient = useQueryClient();
  const refresh = useRefresh();
  return useMutation({
    mutationFn: (rules: VizRule[]) => centerApi.orderRules(rules.map((r) => r.id)),
    onMutate: async (rules) => {
      await queryClient.cancelQueries({ queryKey: centerKeys.rules });
      const before = queryClient.getQueryData<{ items: VizRule[] }>(centerKeys.rules);
      queryClient.setQueryData(centerKeys.rules, { items: rules });
      return { before };
    },
    onSuccess: (answer) => {
      queryClient.setQueryData(centerKeys.rules, answer);
      void refresh();
    },
    onError: (error, _, context) => {
      if (context?.before) queryClient.setQueryData(centerKeys.rules, context.before);
      toast.error(errorMessage(error, "Couldn’t change the order."));
    },
  });
}

/** "Which rule would match?": every rule, condition by condition, and what would show. */
export function useRuleCheck() {
  return useMutation({
    mutationFn: async (moment: PickMoment) => {
      const [test, pick] = await Promise.all([centerApi.testRules(moment), centerApi.pick(moment)]);
      return { test: test.items, pick };
    },
  });
}
