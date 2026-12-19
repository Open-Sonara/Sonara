"use client";

/**
 * Sonara Insights (Phase 43, 58.35): one widget of a dashboard. It asks for its own numbers, so it loads, fails and is
 * counted again by itself. While the dashboard is edited it also has a strip to move, size, change and remove it.
 */
import { ArrowLeft, ArrowRight, Copy, Download, EllipsisVertical, GripVertical, ListMusic, ListPlus, MoveDiagonal2, Pencil, RefreshCw, Trash2 } from "lucide-react";
import { type KeyboardEvent, type PointerEvent, type ReactNode, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuGroup,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuSeparator,
  DropdownMenuSub,
  DropdownMenuSubContent,
  DropdownMenuSubTrigger,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { useQueryClient } from "@tanstack/react-query";
import type { ChartSelection } from "@/lib/insights/chart";
import { COMPARE_LABELS, periodText } from "@/lib/insights/period";
import type { FilterNode } from "@/lib/insights/types";
import { useInsightsStatus } from "@/lib/insights/use-insights";
import { MAX_COLUMNS, MAX_ROWS, sizeOf, sizeText } from "@/lib/insights/w4/dashboard";
import { listsTracks } from "@/lib/insights/w4/report";
import type { Widget, WidgetAnswer, WidgetSize } from "@/lib/insights/w4/types";
import { refreshWidgets, useWidget } from "@/lib/insights/w4/use-dashboards";
import type { WidgetAsk } from "@/lib/insights/w4/widget-answers";
import { cn } from "@/lib/utils";
import { formatDateTime } from "@/lib/utils/format";
import type { Behind } from "../behind/behind-sheet";
import { ExportDialog } from "../export-dialog";
import { ExplainButton, explainedBy } from "../methodology";
import { PlaylistDialog, useCanMakePlaylists } from "../playlist-dialog";
import { WidgetBody } from "./widget-body";

export interface WidgetEditing {
  sections: readonly string[];
  section: number;
  first: boolean;
  last: boolean;
  columns: number;
  /** What the server said about it when the dashboard was to be saved. */
  problem?: string;
  onGrip: (event: PointerEvent<HTMLButtonElement>) => void;
  onGripKey: (event: KeyboardEvent<HTMLButtonElement>) => void;
  onCorner: (event: PointerEvent<HTMLButtonElement>) => void;
  onEdit: () => void;
  onCopy: () => void;
  onRemove: () => void;
  onStep: (by: -1 | 1) => void;
  onSection: (section: number) => void;
  onSize: (size: WidgetSize) => void;
}

/** The definition of the number a widget draws. */
function termOf(answer: WidgetAnswer | undefined, metric: string | null | undefined): { term: string | null; label: string } {
  const metrics = answer?.result?.columns.filter((c) => c.kind === "metric") ?? [];
  const column = metrics.find((c) => c.key === metric) ?? metrics[0];
  return { term: answer?.result && column ? explainedBy(String(answer.result.query.dataset), column) : null, label: column?.label ?? "" };
}

/** What is different from the rest of the page. */
export function ownWays(widget: Widget): string[] {
  const out = [];
  if (widget.period) out.push(`${periodText(widget.period)}, whatever the dashboard shows.`);
  if (widget.compare === "none") out.push("Not compared, whatever the dashboard compares.");
  else if (typeof widget.compare === "string") out.push(`Compared with ${COMPARE_LABELS[widget.compare].toLocaleLowerCase()}, whatever the dashboard compares.`);
  return out;
}

export function WidgetCard({
  ask,
  title,
  level = 3,
  onBehind,
  editing,
}: {
  ask: Omit<WidgetAsk, "fresh">;
  title: string;
  level?: 3 | 4;
  onBehind: (behind: Behind) => void;
  editing?: WidgetEditing;
}) {
  const { widget, frame } = ask;
  const client = useQueryClient();
  const state = useWidget(ask);
  const canCreate = useInsightsStatus().data?.can_create ?? false;
  const [open, setOpen] = useState<"export" | "playlist" | null>(null);
  const makes = useCanMakePlaylists().any;
  const { answer } = state;
  // A text says itself what it's about: only a title somebody gave it stands above it
  const shown = { type: widget.type, title: widget.type === "text" ? widget.title.trim() : widget.type === "module" && !widget.title ? (answer?.module?.label ?? title) : title, size: sizeOf(widget), options: widget.options ?? {} };
  const question = answer?.result && answer.query ? answer.query : null;
  const tracks = makes && question?.dimensions?.length === 1 && listsTracks(answer?.result ?? null);
  const { term, label } = termOf(answer, widget.options?.metric);
  const select = (selection: ChartSelection) => {
    if (!question) return;
    const drill = (selection.drill ?? null) as FilterNode | null;
    if (drill === null && (question.dimensions?.length ?? 0) > 0) toast("There is no list for this one: it stands for several.");
    else onBehind({ title: selection.label, question, drill, from: shown.title === selection.label ? undefined : shown.title });
  };
  const actions = editing ? undefined : widget.type === "text" ? undefined : (
    <div className="-mt-1 -mr-1.5 flex items-center">
      <ExplainButton term={term} label={label || shown.title} className="size-7" />
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <Button variant="ghost" size="icon-sm" className="text-muted-foreground" aria-label={`More about “${shown.title}”`} data-testid="widget-menu">
            <EllipsisVertical aria-hidden />
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end" className="w-56">
          {question && (
            <DropdownMenuItem onSelect={() => onBehind({ title: shown.title, question, drill: null })}>
              <ListMusic aria-hidden /> What is behind this
            </DropdownMenuItem>
          )}
          {tracks && (
            <DropdownMenuItem onSelect={() => setOpen("playlist")}>
              <ListPlus aria-hidden /> Make a playlist
            </DropdownMenuItem>
          )}
          <DropdownMenuItem onSelect={() => void refreshWidgets(client, [widget], frame)}>
            <RefreshCw aria-hidden /> Count again
          </DropdownMenuItem>
          {question && canCreate && (
            <DropdownMenuItem onSelect={() => setOpen("export")}>
              <Download aria-hidden /> Save as a file
            </DropdownMenuItem>
          )}
          {answer?.result && (
            <>
              <DropdownMenuSeparator />
              <DropdownMenuLabel className="text-xs font-normal text-muted-foreground">Counted {formatDateTime(answer.result.computed_at)}</DropdownMenuLabel>
            </>
          )}
        </DropdownMenuContent>
      </DropdownMenu>
    </div>
  );
  return (
    <>
      {editing && <EditStrip widget={widget} title={shown.title || title} {...editing} />}
      <WidgetBody
        widget={shown}
        answer={answer}
        loading={state.loading}
        refreshing={state.refreshing}
        error={state.error}
        onRetry={state.retry}
        onCount={state.countInBackground}
        counting={state.counting}
        level={level}
        actions={actions}
        onSelect={editing ? undefined : select}
        extra={ownWays(widget)}
      />
      {open === "playlist" && question && answer?.result && <PlaylistDialog source={{ query: question }} name={`${shown.title}, ${answer.result.period.label}`} onClose={() => setOpen(null)} />}
      {open === "export" && question && answer?.result && (
        <ExportDialog ask={{ kind: "query", query: question }} result={answer.result} chart={shown.type === "text" || shown.type === "module" ? undefined : { type: shown.type, metric: widget.options?.metric ?? undefined }} name={shown.title} onClose={() => setOpen(null)} />
      )}
    </>
  );
}

function MenuSub({ label, children }: { label: string; children: ReactNode }) {
  return (
    <DropdownMenuSub>
      <DropdownMenuSubTrigger>{label}</DropdownMenuSubTrigger>
      <DropdownMenuSubContent className="max-h-72 min-w-40 overflow-y-auto">{children}</DropdownMenuSubContent>
    </DropdownMenuSub>
  );
}

const numbers = (most: number) => Array.from({ length: most }, (_, i) => i + 1);

function EditStrip({ widget, title, sections, section, first, last, columns, problem, onGrip, onGripKey, onCorner, onEdit, onCopy, onRemove, onStep, onSection, onSize }: WidgetEditing & { widget: Widget; title: string }) {
  const size = sizeOf(widget);
  return (
    <>
      <div className="mb-3 flex min-w-0 items-center gap-1 border-b pb-2" role="group" aria-label={`Change “${title}”`}>
        <Button
          variant="ghost"
          size="icon-sm"
          className="cursor-grab touch-none text-muted-foreground active:cursor-grabbing"
          aria-label={`Move “${title}”`}
          aria-describedby="dashboard-move-hint"
          onPointerDown={onGrip}
          onKeyDown={onGripKey}
          data-grip={widget.id}
        >
          <GripVertical aria-hidden />
        </Button>
        <span className="min-w-0 flex-1 truncate text-xs text-muted-foreground" aria-hidden>
          {size.w} × {size.h}
        </span>
        <Button variant="ghost" size="icon-sm" onClick={onEdit} aria-label={`Change what “${title}” shows`} data-testid="widget-edit">
          <Pencil aria-hidden />
        </Button>
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <Button variant="ghost" size="icon-sm" aria-label={`Place and size of “${title}”`} data-testid="widget-edit-menu">
              <EllipsisVertical aria-hidden />
            </Button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end" className="w-52">
            <DropdownMenuGroup>
              <DropdownMenuItem disabled={first} onSelect={() => onStep(-1)}>
                <ArrowLeft aria-hidden /> Move earlier
              </DropdownMenuItem>
              <DropdownMenuItem disabled={last} onSelect={() => onStep(1)}>
                <ArrowRight aria-hidden /> Move later
              </DropdownMenuItem>
              {sections.length > 1 && (
                <MenuSub label="Move to section">
                  <DropdownMenuRadioGroup value={String(section)} onValueChange={(v) => onSection(Number(v))}>
                    {sections.map((name, i) => (
                      <DropdownMenuRadioItem key={i} value={String(i)}>
                        <span className="max-w-48 truncate">{name}</span>
                      </DropdownMenuRadioItem>
                    ))}
                  </DropdownMenuRadioGroup>
                </MenuSub>
              )}
            </DropdownMenuGroup>
            <DropdownMenuSeparator />
            <MenuSub label={`Width: ${size.w} of ${MAX_COLUMNS}`}>
              <DropdownMenuRadioGroup value={String(size.w)} onValueChange={(v) => onSize({ ...size, w: Number(v) })}>
                {numbers(MAX_COLUMNS).map((n) => (
                  <DropdownMenuRadioItem key={n} value={String(n)}>
                    {n === 1 ? "1 column" : `${n} columns`}
                  </DropdownMenuRadioItem>
                ))}
              </DropdownMenuRadioGroup>
            </MenuSub>
            <MenuSub label={`Height: ${size.h} of ${MAX_ROWS}`}>
              <DropdownMenuRadioGroup value={String(size.h)} onValueChange={(v) => onSize({ ...size, h: Number(v) })}>
                {numbers(MAX_ROWS).map((n) => (
                  <DropdownMenuRadioItem key={n} value={String(n)}>
                    {n === 1 ? "1 row" : `${n} rows`}
                  </DropdownMenuRadioItem>
                ))}
              </DropdownMenuRadioGroup>
            </MenuSub>
            <DropdownMenuSeparator />
            <DropdownMenuItem onSelect={onCopy}>
              <Copy aria-hidden /> Duplicate
            </DropdownMenuItem>
            <DropdownMenuItem variant="destructive" onSelect={onRemove}>
              <Trash2 aria-hidden /> Remove
            </DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
        <Button variant="ghost" size="icon-sm" onClick={onRemove} aria-label={`Remove “${title}”`} data-testid="widget-remove">
          <Trash2 aria-hidden />
        </Button>
      </div>
      {problem && (
        <p role="alert" className="mb-3 text-sm text-destructive">
          {problem}
        </p>
      )}
      {columns > 0 && (
        <button
          type="button"
          tabIndex={-1}
          aria-hidden
          className={cn("absolute right-0 bottom-0 z-10 hidden size-7 cursor-nwse-resize touch-none place-items-center rounded-br-2xl text-muted-foreground hover:text-foreground @lg:grid")}
          onPointerDown={onCorner}
          title={sizeText(size)}
          data-corner={widget.id}
        >
          <MoveDiagonal2 className="size-4" aria-hidden />
        </button>
      )}
    </>
  );
}
