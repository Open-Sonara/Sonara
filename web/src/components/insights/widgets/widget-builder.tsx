"use client";

/**
 * Sonara Insights (Phase 43, 58.36): making or changing a widget, for dashboards and reports: a ready-made one, an answer to
 * a question of one's own (what, split by what, filtered, in which order, how many), a text, or what a module offers. The
 * preview beside it asks with the person's own data, and says which ways of drawing fit and why the others don't.
 */
import { useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { useEffect, useId, useMemo, useState } from "react";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { EmptyState, ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Textarea } from "@/components/ui/textarea";
import { isApiError } from "@/lib/api/errors";
import { retryInsights } from "@/lib/insights/api";
import type { ChartType } from "@/lib/insights/chart";
import { insightsKeys } from "@/lib/insights/keys";
import type { InsightsVocabulary } from "@/lib/insights/types";
import { useInsightsVocabulary } from "@/lib/insights/use-insights";
import { extensionsApi } from "@/lib/insights/w4/api";
import { bestType, type Building, buildingOf, ONE_NUMBER, type Source, startQuestion, type TypeChoice, typesFor, widgetOf } from "@/lib/insights/w4/building";
import { MAX_COLUMNS, MAX_ROWS, NAME_MAX, NOTE_MAX, sizeOf, TEXT_MAX, widgetTitle } from "@/lib/insights/w4/dashboard";
import { sentence } from "@/lib/insights/w4/filter-tree";
import type { InsightsExtension, Widget, WidgetPreset } from "@/lib/insights/w4/types";
import { usePresets, useWidget } from "@/lib/insights/w4/use-dashboards";
import type { PageFrame } from "@/lib/insights/w4/widget-answers";
import { cn } from "@/lib/utils";
import { MODULES_PAGE, WidgetBody } from "../dashboards/widget-body";
import { FilterPart, OwnTimes, QuestionForm } from "./question-form";

const SOURCES: Record<Source, string> = { ready: "Ready-made", question: "A question", text: "Text", module: "From a module" };
/** What a new question is about until something else is chosen. */
const FIRST = ["listening", "history_days", "usage", "library"];
const NOTHING: Widget = { id: "new", type: "text", title: "" };

export function useModuleWidgets(enabled = true) {
  return useQuery({
    queryKey: [...insightsKeys.vocabulary, "extensions"],
    queryFn: extensionsApi.list,
    staleTime: 60_000,
    retry: retryInsights,
    select: (d) => d.items.filter((e) => e.kind === "widget" || e.kind === "report"),
    enabled,
  });
}

export function WidgetBuilder({ widget, frame, what = "dashboard", onDone, onClose }: { widget?: Widget; frame: PageFrame; what?: "dashboard" | "report"; onDone: (widget: Widget) => void; onClose: () => void }) {
  const vocabulary = useInsightsVocabulary();
  const presets = usePresets();
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="grid h-[min(100dvh-1rem,56rem)] max-w-[calc(100%-1rem)] grid-rows-[auto_minmax(0,1fr)] sm:max-w-5xl" data-testid="widget-builder">
        <DialogHeader>
          <DialogTitle>{widget ? "Change the widget" : "Add a widget"}</DialogTitle>
          <DialogDescription>The preview shows your own numbers.</DialogDescription>
        </DialogHeader>
        {vocabulary.isError || presets.isError ? (
          <ErrorState
            error={vocabulary.error ?? presets.error}
            title="Couldn’t load what can be shown"
            onRetry={() => {
              void vocabulary.refetch();
              void presets.refetch();
            }}
            className="self-start"
          />
        ) : !vocabulary.data || !presets.data ? (
          <LoadingRegion label="Loading what can be shown">
            <ListSkeleton rows={5} />
          </LoadingRegion>
        ) : (
          <Builder given={widget} frame={frame} what={what} vocabulary={vocabulary.data} presets={presets.data} onDone={onDone} onClose={onClose} />
        )}
      </DialogContent>
    </Dialog>
  );
}

function Builder({
  given,
  frame,
  what,
  vocabulary,
  presets,
  onDone,
  onClose,
}: {
  given?: Widget;
  frame: PageFrame;
  what: "dashboard" | "report";
  vocabulary: InsightsVocabulary;
  presets: readonly WidgetPreset[];
  onDone: (widget: Widget) => void;
  onClose: () => void;
}) {
  const { datasets } = vocabulary;
  const [b, setB] = useState<Building>(() => buildingOf(given));
  const modules = useModuleWidgets().data ?? [];
  const set = (change: Partial<Building>) => setB((now) => ({ ...now, ...change }));
  const preset = presets.find((p) => p.key === b.preset);
  const dataset = datasets.find((d) => d.key === (b.source === "ready" ? preset?.query.dataset : b.question?.dataset)) ?? null;
  // What it was drawn as last: kept while a changed question is on its way.
  const [drawn, setDrawn] = useState<ChartType>(b.type ?? preset?.type ?? "table");
  // Asked as a table, which takes every question: how it's drawn is decided here and needs no other answer.
  const asking = useSettled(widgetOf({ ...b, title: "", note: "" }, "table", presets));
  const state = useWidget({ dashboardId: null, widget: asking ?? NOTHING, frame, saved: false, now: {} });
  const result = asking && asking.type !== "text" ? (state.answer?.result ?? null) : null;
  const metric = b.metric ?? preset?.options.metric ?? null;
  const choices = result ? typesFor(result, metric) : null;
  const wish = b.type ?? (b.source === "ready" ? (preset?.type ?? null) : null);
  const fits = choices && result ? (wish && choices.find((c) => c.type === wish)?.ok ? wish : bestType(result, choices)) : (wish ?? drawn);
  if (fits !== drawn) setDrawn(fits);
  const widget = widgetOf(b, fits, presets);
  const refused = isApiError(state.error) && state.error.status === 422 ? [...new Set(Object.values(state.error.fields).flat().map(sentence))] : null;
  const problem = b.source === "question" || b.source === "ready" ? (refused ? (refused.length ? refused : [sentence((state.error as Error).message)]) : null) : null;
  const title = widget ? widgetTitle(widget, { presets, datasets, titles: {} }) : "";
  const sources: Source[] = ["ready", "question", "text", ...(modules.length || b.source === "module" ? (["module"] as const) : [])];

  const toSource = (source: Source) =>
    set({ source, ...(source === "question" && !b.question && datasets[0] ? { question: startQuestion(FIRST.flatMap((key) => datasets.find((d) => d.key === key) ?? [])[0] ?? datasets[0]) } : {}) });
  const wishMissed = wish && choices ? choices.find((c) => c.type === wish && !c.ok) : undefined;

  return (
    <form
      className="grid min-h-0 grid-rows-[minmax(0,1fr)_auto] gap-4"
      noValidate
      onSubmit={(e) => {
        e.preventDefault();
        e.stopPropagation();
        if (widget && !problem) onDone(widget);
      }}
    >
      <div className="-mx-4 grid min-h-0 content-start gap-6 overflow-y-auto overscroll-contain px-4 lg:grid-cols-2 lg:content-stretch lg:overflow-hidden">
        <div className="grid min-w-0 content-start gap-5 lg:-mx-1 lg:overflow-y-auto lg:overscroll-contain lg:px-1 lg:pb-2">
          <Tabs value={b.source} onValueChange={(v) => toSource(v as Source)} className="gap-4">
            <TabsList className="h-auto max-w-full flex-wrap justify-start" aria-label="Kind of widget">
              {sources.map((s) => (
                <TabsTrigger key={s} value={s} className="min-h-7" data-testid={`builder-${s}`}>
                  {SOURCES[s]}
                </TabsTrigger>
              ))}
            </TabsList>
            <TabsContent value="ready" className="grid gap-4">
              <ReadyMade presets={presets} chosen={b.preset} onChoose={(key) => set({ preset: key, type: null, metric: null, size: null, filters: null })} />
              {preset && dataset && (
                <>
                  <FilterPart dataset={dataset} value={b.filters} onChange={(filters) => set({ filters })} label="Only some of it" />
                  <Button type="button" variant="link" size="sm" className="justify-self-start px-0" onClick={() => set({ source: "question", question: questionFrom(preset, b), filters: null, title: b.title || preset.title })}>
                    Change what it asks
                  </Button>
                </>
              )}
            </TabsContent>
            <TabsContent value="question">
              {b.question && <QuestionForm question={b.question} datasets={datasets} limits={vocabulary.limits} onChange={(question) => set({ question, ...(question.dataset !== b.question?.dataset ? { type: null, metric: null } : {}) })} />}
            </TabsContent>
            <TabsContent value="text">
              <FormField label="Text" hint="# makes a heading, - a list, **bold**, *italic*, and [words](https://…) a link.">
                {(c) => <Textarea {...c} value={b.text} maxLength={TEXT_MAX} rows={8} dir="auto" onChange={(e) => set({ text: e.target.value })} data-testid="builder-text-input" />}
              </FormField>
            </TabsContent>
            <TabsContent value="module">
              <ModuleWidgets items={modules} chosen={b.module} onChoose={(module) => set({ module })} />
            </TabsContent>
          </Tabs>

          {problem && (
            <div role="alert" className="grid gap-1 rounded-lg border border-destructive/30 bg-destructive/5 p-3 text-sm" data-testid="builder-problem">
              {problem.map((p) => (
                <p key={p}>{p}</p>
              ))}
            </div>
          )}
          {(b.source === "ready" ? preset : b.source === "question") && (
            <TypePicker
              choices={choices}
              value={fits}
              labels={vocabulary.widget_types}
              onChange={(type) => set({ type, size: null })}
              missed={wishMissed ? `${labelOf(vocabulary, wishMissed.type)} doesn’t fit this: ${wishMissed.reason}` : null}
            />
          )}
          {choices && ONE_NUMBER.has(fits) && result && result.columns.filter((c) => c.kind === "metric").length > 1 && (
            <FormField label="Which number is drawn">
              {(c) => {
                const metrics = result.columns.filter((x) => x.kind === "metric");
                return <SelectField {...c} value={metric && metrics.some((m) => m.key === metric) ? metric : metrics[0].key} onValueChange={(key) => set({ metric: key })} options={metrics.map((m) => ({ value: m.key, label: m.label }))} />;
              }}
            </FormField>
          )}
          <div className="grid gap-4 border-t pt-4">
            <FormField label="Title" optional hint={b.source === "text" ? undefined : b.title ? undefined : title ? `Without one: “${title}”` : undefined}>
              {(c) => <Input {...c} value={b.title} maxLength={NAME_MAX} dir="auto" onChange={(e) => set({ title: e.target.value })} data-testid="builder-title" />}
            </FormField>
            {b.source !== "text" && (
              <FormField label="Note under it" optional>
                {(c) => <Input {...c} value={b.note} maxLength={NOTE_MAX} dir="auto" onChange={(e) => set({ note: e.target.value })} />}
              </FormField>
            )}
            {what === "dashboard" && widget && <SizeFields size={sizeOf(widget)} onChange={(size) => set({ size })} />}
            {b.source !== "text" && b.source !== "module" && <OwnTimes what={what} frame={frame} period={b.period} compare={b.compare} onPeriod={(period) => set({ period })} onCompare={(compare) => set({ compare })} timeless={dataset?.timeless ?? false} />}
          </div>
        </div>

        <section aria-label="Preview" className="grid min-w-0 content-start gap-2 lg:overflow-y-auto lg:overscroll-contain" data-testid="builder-preview">
          <h3 className="text-sm font-medium text-muted-foreground">Preview</h3>
          <div className="min-h-64 min-w-0 rounded-2xl border bg-card p-4 md:p-5">
            {!widget || (problem && !result) ? (
              <EmptyState title={problem ? "This can’t be asked" : b.source === "text" ? "Nothing written yet" : "Nothing chosen yet"} description={problem ? "Change what it asks." : undefined} className="border-0" />
            ) : (
              <WidgetBody
                widget={{ type: widget.type, title, size: sizeOf(widget), options: widget.options ?? {} }}
                answer={widget.type === "text" ? undefined : state.answer}
                loading={state.loading}
                refreshing={state.refreshing}
                error={state.error}
                onRetry={state.retry}
                onCount={state.countInBackground}
                counting={state.counting}
                level={4}
              />
            )}
          </div>
        </section>
      </div>
      <DialogFooter>
        <Button type="button" variant="outline" onClick={onClose}>
          Cancel
        </Button>
        <Button type="submit" disabled={!widget || problem !== null} data-testid="builder-done">
          {given ? "Use this" : `Add to the ${what}`}
        </Button>
      </DialogFooter>
    </form>
  );
}

/** A value once it hasn't changed for a moment, so nothing is asked between two keys. */
function useSettled<T>(value: T, ms = 300): T {
  const text = JSON.stringify(value);
  const [settled, setSettled] = useState(text);
  useEffect(() => {
    const timer = setTimeout(() => setSettled(text), ms);
    return () => clearTimeout(timer);
  }, [text, ms]);
  return useMemo(() => JSON.parse(settled) as T, [settled]);
}

const labelOf = (vocabulary: InsightsVocabulary, type: string) => vocabulary.widget_types.find((t) => t.id === type)?.label ?? type;

/** The question of a ready-made widget, to change; with the filter somebody put beside it. */
function questionFrom(preset: WidgetPreset, b: Building): Building["question"] {
  const { query } = preset;
  const filters = [query.filters, b.filters].filter((f) => f != null);
  return buildingOf({ id: "new", type: preset.type, title: "", query: { ...query, filters: filters.length > 1 ? { all: filters } : (filters[0] ?? null) } }).question;
}

function ReadyMade({ presets, chosen, onChoose }: { presets: readonly WidgetPreset[]; chosen: string | null; onChoose: (key: string) => void }) {
  const [query, setQuery] = useState("");
  const words = query.toLocaleLowerCase().split(/\s+/).filter(Boolean);
  const found = presets.filter((p) => words.every((w) => `${p.title} ${p.description} ${p.group_label}`.toLocaleLowerCase().includes(w)));
  const groups = [...new Map(found.map((p) => [p.group, p.group_label]))];
  if (presets.length === 0) return <EmptyState title="No ready-made widgets" description="Nothing is recorded yet that they could show." />;
  return (
    <div className="grid gap-3">
      <Input type="search" value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Search" aria-label="Search ready-made widgets" data-testid="builder-search" />
      <p className="sr-only" role="status">
        {query ? `${found.length} found` : ""}
      </p>
      {found.length === 0 && <p className="text-sm text-muted-foreground">Nothing matches “{query}”.</p>}
      <div className="scrollbar-thin grid max-h-80 min-h-0 gap-4 overflow-y-auto overscroll-contain rounded-lg border p-2" tabIndex={0} role="group" aria-label="Ready-made widgets">
        {groups.map(([key, label]) => (
          <section key={key} aria-label={label} className="grid gap-1">
            <h4 className="px-2 text-xs font-medium text-muted-foreground">{label}</h4>
            {found
              .filter((p) => p.group === key)
              .map((p) => (
                <button
                  key={p.key}
                  type="button"
                  aria-pressed={p.key === chosen}
                  onClick={() => onChoose(p.key)}
                  className={cn("grid gap-0.5 rounded-lg px-2 py-1.5 text-left outline-none hover:bg-accent/60 focus-visible:ring-2 focus-visible:ring-ring", p.key === chosen && "bg-accent ring-1 ring-border")}
                  data-testid={`preset-${p.key}`}
                >
                  <span className="text-sm font-medium">{p.title}</span>
                  <span className="text-xs text-pretty text-muted-foreground">{p.description}</span>
                </button>
              ))}
          </section>
        ))}
      </div>
    </div>
  );
}

function ModuleWidgets({ items, chosen, onChoose }: { items: readonly InsightsExtension[]; chosen: Building["module"]; onChoose: (module: NonNullable<Building["module"]>) => void }) {
  return (
    <div className="grid gap-2">
      <ul className="grid gap-1 rounded-lg border p-2">
        {items.map((e) => {
          const on = e.allowed && e.available;
          const pressed = chosen?.module_id === e.module_id && chosen.key === e.key;
          return (
            <li key={e.id}>
              <button
                type="button"
                aria-pressed={pressed}
                disabled={!on}
                onClick={() => onChoose({ module_id: e.module_id, key: e.key })}
                className={cn("grid w-full gap-0.5 rounded-lg px-2 py-1.5 text-left outline-none focus-visible:ring-2 focus-visible:ring-ring", on ? "hover:bg-accent/60" : "text-muted-foreground", pressed && "bg-accent ring-1 ring-border")}
              >
                <span className="text-sm font-medium">{e.label}</span>
                <span className="text-xs text-pretty text-muted-foreground">
                  {e.description} From {e.module_name}.{!e.available ? " The module is turned off." : !e.allowed ? " Not turned on yet." : ""}
                </span>
              </button>
            </li>
          );
        })}
      </ul>
      {items.some((e) => !e.allowed) && (
        <p className="text-sm text-muted-foreground">
          <Link href={MODULES_PAGE} className="rounded-sm font-medium text-foreground underline underline-offset-4 outline-none focus-visible:ring-2 focus-visible:ring-ring">
            Choose what modules may add
          </Link>
        </p>
      )}
    </div>
  );
}

/** The ways an answer can be drawn. Those that don't fit can't be picked, and say why. */
function TypePicker({ choices, value, labels, onChange, missed }: { choices: readonly TypeChoice[] | null; value: ChartType; labels: InsightsVocabulary["widget_types"]; onChange: (type: ChartType) => void; missed: string | null }) {
  const id = useId();
  const [open, setOpen] = useState(false);
  const label = (type: string) => labels.find((t) => t.id === type)?.label ?? type;
  const no = choices?.filter((c) => !c.ok) ?? [];
  const yes = choices?.filter((c) => c.ok).map((c) => c.type) ?? [value];
  const move = (by: number) => {
    const next = yes[(yes.indexOf(value) + by + yes.length) % yes.length];
    onChange(next);
    requestAnimationFrame(() => document.getElementById(`${id}-${next}`)?.focus());
  };
  return (
    <div className="grid gap-2" data-testid="builder-types">
      <p id={id} className="text-sm font-medium">
        Shown as
      </p>
      <div
        role="radiogroup"
        aria-labelledby={id}
        className="flex flex-wrap gap-1.5"
        onKeyDown={(e) => {
          const by = e.key === "ArrowRight" || e.key === "ArrowDown" ? 1 : e.key === "ArrowLeft" || e.key === "ArrowUp" ? -1 : 0;
          if (!by) return;
          e.preventDefault();
          move(by);
        }}
      >
        {yes.map((type) => (
          <Button key={type} id={`${id}-${type}`} type="button" role="radio" aria-checked={type === value} tabIndex={type === value ? 0 : -1} variant="outline" size="sm" className="aria-checked:border-transparent aria-checked:bg-foreground aria-checked:text-background dark:aria-checked:bg-foreground" onClick={() => onChange(type)} data-testid={`type-${type}`}>
            {label(type)}
          </Button>
        ))}
      </div>
      {missed && (
        <p className="text-sm text-pretty text-muted-foreground" role="status">
          {missed}
        </p>
      )}
      {no.length > 0 && (
        <details open={open} className="text-sm text-muted-foreground">
          <summary
            className="flex min-h-6 w-fit cursor-pointer items-center rounded-sm outline-none select-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring"
            onClick={(e) => {
              e.preventDefault();
              setOpen(!open);
            }}
          >
            Why not the other {no.length}?
          </summary>
          <dl className="mt-2 grid gap-2">
            {no.map((c) => (
              <div key={c.type}>
                <dt className="font-medium text-foreground">{label(c.type)}</dt>
                <dd className="text-pretty">{c.reason}</dd>
              </div>
            ))}
          </dl>
        </details>
      )}
    </div>
  );
}

const amounts = (most: number, one: string) => Array.from({ length: most }, (_, i) => ({ value: String(i + 1), label: i === 0 ? `1 ${one}` : `${i + 1} ${one}s` }));

function SizeFields({ size, onChange }: { size: { w: number; h: number }; onChange: (size: { w: number; h: number }) => void }) {
  return (
    <div className="grid grid-cols-2 gap-3">
      <FormField label="Width">{(c) => <SelectField {...c} value={String(size.w)} onValueChange={(v) => onChange({ ...size, w: Number(v) })} options={amounts(MAX_COLUMNS, "column")} />}</FormField>
      <FormField label="Height">{(c) => <SelectField {...c} value={String(size.h)} onValueChange={(v) => onChange({ ...size, h: Number(v) })} options={amounts(MAX_ROWS, "row")} />}</FormField>
    </div>
  );
}

