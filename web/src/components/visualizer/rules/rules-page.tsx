"use client";

/**
 * Sonara Visualizer (Phase 44), U2: `/visualizer/rules`. Rules read as sentences ("When genre is Metal → Pulse, strength
 * 100 %"), in the order they're asked (drag, Alt+↑/↓ or the menu), each on or off; ready-made examples; and "Which rule
 * would match?" for the song that plays or another one.
 */
import { ArrowDown, ArrowDownToLine, ArrowUp, ArrowUpToLine, ListChecks, MoreHorizontal, Pencil, Plus, Trash2, TriangleAlert } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { useEntityLists } from "@/components/flow/editor/entity-picker";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { EmptyState, ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { Switch } from "@/components/ui/switch";
import { errorMessage } from "@/lib/api/errors";
import { useGallery } from "@/lib/viz-app/center/hooks";
import { moved } from "@/lib/viz-app/center/collections";
import { ruleExamples } from "@/lib/viz-app/center/rules";
import type { RuleFields, RuleGroup, VizRule } from "@/lib/viz-app/center/types";
import { useDeleteRule, useOrderRules, useRuleFields, useRules, useToggleRule } from "@/lib/viz-app/center/use-rules";
import { useSaveVizSettings, useVizCapabilities, useVizSettings } from "@/lib/viz-app/use-visualizer";
import { ReorderList, type RowMoves } from "../collections/reorder-list";
import { RuleCheck } from "./rule-check";
import { type RuleDraft, RuleEditor } from "./rule-editor";

const PROBLEMS: Record<NonNullable<VizRule["problem"]>, string> = {
  missing: "What it shows is gone or no longer shared: it’s passed over.",
  category: "What it shows is of a kind you switched off: it’s passed over.",
  unreadable: "It comes from another version of Sonara and can’t be read here: it’s passed over.",
};

/** A rule without conditions fits every moment: it reads "Always → …", not "When always". */
const always = (group: RuleGroup): boolean => ("all" in group ? group.all : group.any).length === 0;

const draftOf = (rule: VizRule): RuleDraft => ({
  id: rule.id,
  rule: {
    conditions: rule.conditions,
    action: rule.action,
    name: rule.name,
    enabled: rule.enabled,
  },
  names: rule.names,
});
const NEW: RuleDraft = {
  id: null,
  rule: { conditions: { all: [] }, action: {} },
  names: {},
};

function RuleRow({ rule, editable, moves, onEdit, onDelete }: { rule: VizRule; editable: boolean; moves: RowMoves; onEdit: () => void; onDelete: () => void }) {
  const toggle = useToggleRule();
  return (
    <div className="flex min-w-0 flex-1 items-start gap-3 py-2" data-testid="viz-rule" data-id={rule.id}>
      <Switch checked={rule.enabled} disabled={!editable} onCheckedChange={(on) => toggle.mutate({ rule, enabled: on })} aria-label={`Use the rule ${rule.name}`} className="mt-0.5" />
      <div className={`grid min-w-0 flex-1 gap-0.5 ${rule.enabled ? "" : "opacity-60"}`}>
        <span className="text-sm font-medium">{rule.name}</span>
        <p className="text-sm text-pretty text-muted-foreground">
          {always(rule.conditions) ? (
            <span className="text-foreground">Always</span>
          ) : (
            <>
              <span className="text-foreground">When</span> {rule.when}
            </>
          )}{" "}
          <span aria-hidden>→</span>
          <span className="sr-only">, then</span> <span className="text-foreground">{rule.then}</span>
        </p>
        {rule.problem && (
          <p className="flex items-center gap-1.5 text-xs text-[color-mix(in_oklab,var(--warning)_80%,black)] dark:text-warning">
            <TriangleAlert aria-hidden className="size-3.5 shrink-0" />
            {PROBLEMS[rule.problem]}
          </p>
        )}
      </div>
      {editable && (
        <DropdownMenu modal={false}>
          <DropdownMenuTrigger asChild>
            <Button variant="ghost" size="icon-sm" aria-label={`More for ${rule.name}`} data-testid="viz-rule-menu">
              <MoreHorizontal aria-hidden />
            </Button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end">
            <DropdownMenuItem onSelect={onEdit}>
              <Pencil aria-hidden /> Change
            </DropdownMenuItem>
            <DropdownMenuSeparator />
            <DropdownMenuItem disabled={moves.first} onSelect={() => moves.move("up")}>
              <ArrowUp aria-hidden /> Move up
            </DropdownMenuItem>
            <DropdownMenuItem disabled={moves.last} onSelect={() => moves.move("down")}>
              <ArrowDown aria-hidden /> Move down
            </DropdownMenuItem>
            <DropdownMenuItem disabled={moves.first} onSelect={() => moves.move("top")}>
              <ArrowUpToLine aria-hidden /> Move to the top
            </DropdownMenuItem>
            <DropdownMenuItem disabled={moves.last} onSelect={() => moves.move("bottom")}>
              <ArrowDownToLine aria-hidden /> Move to the end
            </DropdownMenuItem>
            <DropdownMenuSeparator />
            <DropdownMenuItem variant="destructive" onSelect={onDelete} data-testid="viz-rule-delete">
              <Trash2 aria-hidden /> Delete
            </DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
      )}
    </div>
  );
}

function Examples({ fields, rules, onUse }: { fields: RuleFields; rules: readonly VizRule[]; onUse: (draft: RuleDraft) => void }) {
  const gallery = useGallery();
  const lists = useEntityLists(new Set(["genre"]), undefined);
  const genres = lists.options.genre ?? [];
  // One that's in the list already (by its name) isn't offered again.
  const taken = new Set(rules.map((r) => r.name.toLowerCase()));
  const examples = ruleExamples({ fields: fields.fields, presets: gallery.data?.items ?? [], genres }).filter((e) => !taken.has((e.rule.name ?? e.title).toLowerCase()));
  if (!examples.length) return null;
  return (
    <section aria-labelledby="viz-rule-examples" className="grid gap-3">
      <div className="grid gap-0.5">
        <h3 id="viz-rule-examples" className="text-base font-semibold tracking-tight">
          Ready-made
        </h3>
        <p className="text-sm text-muted-foreground">Start from one of these: you see it and can change it before it’s added.</p>
      </div>
      <ul className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
        {examples.map((example) => (
          <li key={example.key} className="grid content-between gap-3 rounded-xl border p-4" data-testid="viz-rule-example">
            <div className="grid gap-1">
              <span className="text-sm font-medium">{example.title}</span>
              <p className="text-sm text-muted-foreground">{example.description}</p>
            </div>
            <Button
              variant="outline"
              size="sm"
              className="justify-self-start"
              onClick={() =>
                onUse({
                  id: null,
                  rule: example.rule,
                  missing: example.missing,
                  names: Object.fromEntries(genres.map((g) => [g.value, g.label])),
                })
              }
            >
              <Plus aria-hidden />
              Use this
            </Button>
          </li>
        ))}
      </ul>
    </section>
  );
}

export function RulesPage() {
  const rules = useRules();
  const fields = useRuleFields();
  const settings = useVizSettings().data?.settings ?? null;
  const saveSettings = useSaveVizSettings();
  const editable = useVizCapabilities().data?.can_edit ?? false;
  const order = useOrderRules();
  const remove = useDeleteRule();
  const [draft, setDraft] = useState<RuleDraft | null>(null);
  const [deleting, setDeleting] = useState<VizRule | null>(null);
  const items = rules.data?.items ?? [];
  const on = settings?.rules_enabled ?? true;
  const full = fields.data ? items.length >= fields.data.limits.rules : false;
  return (
    <section aria-labelledby="viz-rules-title" className="grid min-w-0 gap-6">
      <div className="grid gap-1">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <h2 id="viz-rules-title" className="text-xl font-semibold tracking-tight">
            Rules
          </h2>
          {editable && fields.data && (
            <Button onClick={() => setDraft(NEW)} disabled={full} title={full ? `At most ${fields.data.limits.rules} rules.` : undefined} data-testid="viz-rule-new">
              <Plus aria-hidden />
              New rule
            </Button>
          )}
        </div>
        <p className="max-w-2xl text-sm text-pretty text-muted-foreground">
          Rules choose what the visualizer shows for a song, a time of day or a device. They’re asked from the top: the first that fits decides.
        </p>
      </div>
      {settings && (
        <div className="flex max-w-2xl items-start justify-between gap-4 rounded-lg border p-3">
          <div className="grid gap-0.5">
            <label htmlFor="viz-rules-on" className="text-sm font-medium">
              Use rules
            </label>
            <p id="viz-rules-on-d" className="text-xs text-muted-foreground">
              Off: they stay here, but the visualizer goes by your other settings.
            </p>
          </div>
          <Switch
            id="viz-rules-on"
            checked={on}
            disabled={saveSettings.isPending}
            onCheckedChange={(next) =>
              saveSettings.mutate(
                { rules_enabled: next },
                {
                  onError: (error) => toast.error(errorMessage(error, "Couldn’t save that.")),
                },
              )
            }
            aria-describedby="viz-rules-on-d"
            data-testid="viz-rules-enabled"
          />
        </div>
      )}
      {rules.isPending || fields.isPending ? (
        <LoadingRegion label="Loading the rules">
          <ListSkeleton rows={3} />
        </LoadingRegion>
      ) : !rules.data || !fields.data ? (
        <ErrorState error={rules.error ?? fields.error} title="Couldn’t load the rules" onRetry={() => void Promise.all([rules.refetch(), fields.refetch()])} />
      ) : (
        <>
          {items.length === 0 ? (
            <EmptyState icon={ListChecks} title="No rules yet" description="Without rules the visualizer shows what your settings say: the preset you chose, or the rotation." />
          ) : (
            <ReorderList
              items={items}
              keyOf={(r) => r.id}
              nameOf={(r) => r.name}
              label="Rules, the first that fits decides"
              disabled={!editable || order.isPending}
              onMove={(from, to) => order.mutate(moved(items, from, to))}
              className={`divide-y rounded-xl border px-3 ${on ? "" : "opacity-70"}`}
              rowClassName="rounded-none"
              testId="viz-rules"
            >
              {(rule, moves) => <RuleRow rule={rule} editable={editable} moves={moves} onEdit={() => setDraft(draftOf(rule))} onDelete={() => setDeleting(rule)} />}
            </ReorderList>
          )}
          {/* With no rule yet, the examples come first and there's nothing to check. */}
          {items.length > 0 && <RuleCheck />}
          {editable && <Examples fields={fields.data} rules={items} onUse={setDraft} />}
          {fields.data && <RuleEditor draft={draft} fields={fields.data} onClose={() => setDraft(null)} />}
        </>
      )}
      <ConfirmDialog
        open={deleting !== null}
        onOpenChange={(open) => !open && setDeleting(null)}
        title={`Delete the rule “${deleting?.name ?? ""}”?`}
        description="It’s gone for good. What it shows stays."
        confirmLabel="Delete"
        destructive
        onConfirm={() => deleting && remove.mutate(deleting)}
      />
    </section>
  );
}
