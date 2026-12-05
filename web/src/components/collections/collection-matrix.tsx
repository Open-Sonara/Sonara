"use client";

import { keepPreviousData, useInfiniteQuery } from "@tanstack/react-query";
import { useVirtualizer } from "@tanstack/react-virtual";
import { Grid3x3, List, Table2 } from "lucide-react";
import Link from "next/link";
import { useEffect, useMemo, useRef, useState, type KeyboardEvent } from "react";
import { usePhone } from "@/components/library/menu-sheet";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { SelectField } from "@/components/ui/fields";
import { Table, TableBody, TableCaption, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import type { UUID } from "@/lib/api/types";
import { CELL_STATES, cellName, experienceApi, experienceKeys, stateCounts, type CellState, type MatrixCell, type MatrixParams, type MatrixRow } from "@/lib/collections/experience";
import { REQUIREMENT_QUALITY_LABELS } from "@/lib/quality/automation";
import { cn } from "@/lib/utils";

export const ROW_HEIGHT = 44;
export const CELL_WIDTH = 40;
export const LABEL_WIDTH = 220;
const HEADER_HEIGHT = 32;
const PAGE = 20;

/** Tints that go with each state's symbol and words (never the only cue). Text stays the foreground colour. */
export const STATE_CLASSES: Record<CellState, string> = {
  owned: "bg-success/20 border-success/50",
  missing: "bg-destructive/15 border-destructive/50 border-dashed",
  awaiting_acquisition: "bg-primary/15 border-primary/50",
  review: "bg-warning/20 border-warning/60",
  excluded: "bg-muted border-border text-muted-foreground",
  temporarily_unavailable: "bg-warning/10 border-warning/60 border-dashed",
  below_quality: "bg-success/10 border-warning/60 border-dotted",
  upgrade_available: "bg-success/10 border-success/50 border-dotted",
  not_available: "bg-muted border-border border-dotted text-muted-foreground",
};

const STATE_HELP: Record<CellState, string> = {
  owned: "The library has a recording that satisfies it, and it can play now.",
  missing: "No recording in the library satisfies it yet.",
  awaiting_acquisition: "A missing recording that’s being searched for, wishlisted, requested or downloaded.",
  review: "A possible match or candidate waits for someone to confirm it.",
  excluded: "Left out of this collection: it doesn’t count towards completeness.",
  temporarily_unavailable: "Owned, but its file can’t be reached right now (it stays owned).",
  below_quality: "Owned, but below the quality this collection’s quality profile wants. It still counts as owned.",
  upgrade_available: "Owned, and Sonara Quality found a better version of it.",
  not_available: "The library has it, but your account’s content restrictions hide it.",
};

function rowSummary(row: MatrixRow): string {
  if (!row.eligible) return "Nothing to collect";
  return `${row.owned.toLocaleString("en-US")} of ${row.eligible.toLocaleString("en-US")}${row.complete ? " · complete" : ""}`;
}

function CellButton({ row, cell, rowIndex, colIndex, active, onInspect, onKeyDown }: {
  row: MatrixRow;
  cell: MatrixCell;
  rowIndex: number;
  colIndex: number;
  active: boolean;
  onInspect: (row: MatrixRow, cell: MatrixCell) => void;
  onKeyDown: (event: KeyboardEvent<HTMLButtonElement>, rowIndex: number, colIndex: number) => void;
}) {
  const state = CELL_STATES[cell.state] ?? CELL_STATES.missing;
  return (
    <button
      type="button"
      tabIndex={active ? 0 : -1}
      data-cell={`${rowIndex}:${colIndex}`}
      data-state={cell.state}
      aria-label={cellName(cell)}
      title={`${cell.title ?? "Untitled"}: ${state.label}`}
      onClick={() => onInspect(row, cell)}
      onKeyDown={(e) => onKeyDown(e, rowIndex, colIndex)}
      className={cn(
        "grid size-8 place-items-center rounded-md border text-sm font-semibold outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-1",
        STATE_CLASSES[cell.state],
      )}
    >
      <span aria-hidden>{state.symbol}</span>
    </button>
  );
}

/**
 * The matrix as a grid: releases as rows, requirements as columns, virtualized in both directions. Arrow keys move
 * between cells (Home/End within a row), Enter or Space inspects one.
 */
export function MatrixGrid({ rows, columns, onInspect }: { rows: MatrixRow[]; columns: number; onInspect: (row: MatrixRow, cell: MatrixCell) => void }) {
  const parentRef = useRef<HTMLDivElement>(null);
  const [active, setActive] = useState<[number, number]>([0, 0]);
  const [pendingFocus, setPendingFocus] = useState(false);
  // eslint-disable-next-line react-hooks/incompatible-library -- TanStack Virtual is used as documented
  const rowV = useVirtualizer({ count: rows.length, getScrollElement: () => parentRef.current, estimateSize: () => ROW_HEIGHT, overscan: 6, initialRect: { width: 800, height: 400 } });
  const colV = useVirtualizer({ horizontal: true, count: columns, getScrollElement: () => parentRef.current, estimateSize: () => CELL_WIDTH, overscan: 4, initialRect: { width: 800, height: 400 } });
  const width = LABEL_WIDTH + colV.getTotalSize();

  // After arrow keys scroll another cell into view, focus it once the virtualizer has rendered it.
  useEffect(() => {
    if (!pendingFocus) return;
    let tries = 0;
    let frame = 0;
    const attempt = () => {
      const el = parentRef.current?.querySelector<HTMLButtonElement>(`[data-cell="${active[0]}:${active[1]}"]`);
      if (el) {
        el.focus();
        setPendingFocus(false);
      } else if (tries++ < 10) frame = requestAnimationFrame(attempt);
      else setPendingFocus(false);
    };
    attempt();
    return () => cancelAnimationFrame(frame);
  }, [pendingFocus, active]);

  const move = (event: KeyboardEvent<HTMLButtonElement>, r: number, c: number) => {
    const last = (rows[r]?.cells.length ?? 1) - 1;
    let next: [number, number] | null = null;
    if (event.key === "ArrowRight") next = [r, Math.min(last, c + 1)];
    else if (event.key === "ArrowLeft") next = [r, Math.max(0, c - 1)];
    else if (event.key === "ArrowDown") next = [Math.min(rows.length - 1, r + 1), c];
    else if (event.key === "ArrowUp") next = [Math.max(0, r - 1), c];
    else if (event.key === "Home") next = [r, 0];
    else if (event.key === "End") next = [r, last];
    if (!next) return;
    event.preventDefault();
    const [nr, nc0] = next;
    const nc = Math.min(nc0, Math.max(0, (rows[nr]?.cells.length ?? 1) - 1));
    setActive([nr, nc]);
    rowV.scrollToIndex(nr, { align: "auto" });
    colV.scrollToIndex(nc, { align: "auto" });
    setPendingFocus(true);
  };

  return (
    <div
      ref={parentRef}
      role="grid"
      aria-label="Releases and their recordings"
      aria-rowcount={rows.length + 1}
      aria-colcount={columns + 1}
      className="relative h-[min(60vh,560px)] min-w-0 overflow-auto rounded-2xl border bg-card"
      data-testid="collection-matrix-grid"
    >
      <div style={{ height: rowV.getTotalSize() + HEADER_HEIGHT, width, position: "relative" }}>
        <div role="row" aria-rowindex={1} className="sticky top-0 z-20 border-b bg-card" style={{ height: HEADER_HEIGHT, width }}>
          <div role="columnheader" aria-colindex={1} className="sticky left-0 z-30 flex h-full items-center bg-card px-3 text-xs font-medium text-muted-foreground" style={{ width: LABEL_WIDTH }}>
            Release
          </div>
          {colV.getVirtualItems().map((col) => (
            <div
              key={col.key}
              role="columnheader"
              aria-colindex={col.index + 2}
              className="absolute top-0 grid h-full place-items-center text-xs tabular-nums text-muted-foreground"
              style={{ left: LABEL_WIDTH + col.start, width: col.size }}
            >
              {col.index + 1}
            </div>
          ))}
        </div>
        {rowV.getVirtualItems().map((vr) => {
          const row = rows[vr.index];
          if (!row) return null;
          return (
            <div key={row.id} role="row" aria-rowindex={vr.index + 2} className="absolute left-0 border-b" style={{ top: HEADER_HEIGHT + vr.start, height: vr.size, width }} data-testid="matrix-row">
              <div role="rowheader" aria-colindex={1} className="sticky left-0 z-10 grid h-full content-center bg-card px-3" style={{ width: LABEL_WIDTH }}>
                <span className="truncate text-sm font-medium">{row.title}</span>
                <span className="truncate text-xs text-muted-foreground">
                  {[row.release_date?.slice(0, 4), row.edition_label, rowSummary(row)].filter(Boolean).join(" · ")}
                </span>
              </div>
              {colV.getVirtualItems().map((col) => {
                const cell = row.cells[col.index];
                return (
                  <div key={col.key} role="gridcell" aria-colindex={col.index + 2} className="absolute top-0 grid h-full place-items-center" style={{ left: LABEL_WIDTH + col.start, width: col.size }}>
                    {cell && (
                      <CellButton
                        row={row}
                        cell={cell}
                        rowIndex={vr.index}
                        colIndex={col.index}
                        active={active[0] === vr.index && active[1] === col.index}
                        onInspect={onInspect}
                        onKeyDown={move}
                      />
                    )}
                  </div>
                );
              })}
            </div>
          );
        })}
      </div>
    </div>
  );
}

/** The matrix as lists: one release after another with its recordings and their states in words (phones, screen readers). */
export function MatrixList({ rows, onInspect }: { rows: MatrixRow[]; onInspect: (row: MatrixRow, cell: MatrixCell) => void }) {
  return (
    <div className="grid min-w-0 gap-3" data-testid="collection-matrix-list">
      {rows.map((row) => (
        <section key={row.id} aria-label={row.title} className="grid min-w-0 gap-1 rounded-2xl border bg-card p-3">
          <h4 className="flex flex-wrap items-baseline justify-between gap-x-3 text-sm font-semibold">
            <span className="min-w-0 break-words">{row.title}</span>
            <span className="text-xs font-normal text-muted-foreground">{[row.release_date?.slice(0, 4), row.edition_label, rowSummary(row)].filter(Boolean).join(" · ")}</span>
          </h4>
          <ol className="grid gap-0.5">
            {row.cells.map((cell) => (
              <li key={cell.requirement_id}>
                <button
                  type="button"
                  onClick={() => onInspect(row, cell)}
                  className="flex min-h-11 w-full items-center gap-2 rounded-lg px-1.5 text-left text-sm outline-none hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring"
                >
                  <span aria-hidden className={cn("grid size-6 shrink-0 place-items-center rounded-md border text-xs font-semibold", STATE_CLASSES[cell.state])}>
                    {CELL_STATES[cell.state]?.symbol}
                  </span>
                  <span className="w-8 shrink-0 text-xs tabular-nums text-muted-foreground">{cell.label ?? ""}</span>
                  <span className="min-w-0 flex-1 truncate">{cell.title ?? "Untitled"}</span>
                  <span className="shrink-0 text-xs text-muted-foreground">{CELL_STATES[cell.state]?.label}</span>
                </button>
              </li>
            ))}
          </ol>
          {row.truncated && <p className="text-xs text-muted-foreground">Only the first 400 recordings of this release are shown.</p>}
        </section>
      ))}
    </div>
  );
}

/** The matrix as a table: one row per recording, with its release, position, title and state (screen readers, sorting by eye). */
export function MatrixTable({ rows, onInspect }: { rows: MatrixRow[]; onInspect: (row: MatrixRow, cell: MatrixCell) => void }) {
  return (
    <div className="min-w-0 overflow-x-auto rounded-2xl border bg-card" data-testid="collection-matrix-table">
      <Table>
        <TableCaption className="sr-only">The collection’s recordings by release, with their state</TableCaption>
        <TableHeader>
          <TableRow>
            <TableHead scope="col">Release</TableHead>
            <TableHead scope="col">Track</TableHead>
            <TableHead scope="col">Title</TableHead>
            <TableHead scope="col">State</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {rows.flatMap((row) =>
            row.cells.map((cell, i) => (
              <TableRow key={cell.requirement_id}>
                {i === 0 && (
                  <TableHead scope="rowgroup" rowSpan={row.cells.length} className="align-top font-medium whitespace-normal">
                    {row.title}
                    <span className="block text-xs font-normal text-muted-foreground">{rowSummary(row)}</span>
                  </TableHead>
                )}
                <TableCell className="tabular-nums">{cell.label ?? ""}</TableCell>
                <TableCell className="whitespace-normal">
                  <button type="button" className="min-h-6 text-left underline-offset-4 hover:underline focus-visible:underline" onClick={() => onInspect(row, cell)}>
                    {cell.title ?? "Untitled"}
                  </button>
                </TableCell>
                <TableCell>
                  <span className="inline-flex items-center gap-1.5">
                    <span aria-hidden className={cn("grid size-5 place-items-center rounded border text-xs font-semibold", STATE_CLASSES[cell.state])}>
                      {CELL_STATES[cell.state]?.symbol}
                    </span>
                    {CELL_STATES[cell.state]?.label}
                  </span>
                </TableCell>
              </TableRow>
            )),
          )}
        </TableBody>
      </Table>
    </div>
  );
}

function CellDialog({ open, row, cell, onClose }: { open: boolean; row: MatrixRow | null; cell: MatrixCell | null; onClose: () => void }) {
  const state = cell ? CELL_STATES[cell.state] : null;
  return (
    <Dialog open={open} onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="sm:max-w-md" data-testid="matrix-cell-dialog">
        {cell && row && state && (
          <>
            <DialogHeader>
              <DialogTitle>{cell.title ?? "Untitled"}</DialogTitle>
              <DialogDescription>
                {row.title}
                {cell.label ? `, track ${cell.label}` : ""}
                {cell.artist ? ` · ${cell.artist}` : ""}
              </DialogDescription>
            </DialogHeader>
            <dl className="grid gap-x-4 gap-y-1.5 text-sm sm:grid-cols-[max-content_1fr]">
              <dt className="text-muted-foreground">State</dt>
              <dd>
                <span className="font-medium">{state.label}</span>
                <span className="block text-muted-foreground">{STATE_HELP[cell.state]}</span>
              </dd>
              {cell.quality_state && (
                <>
                  <dt className="text-muted-foreground">Quality</dt>
                  <dd data-testid="matrix-cell-quality">{REQUIREMENT_QUALITY_LABELS[cell.quality_state] ?? cell.quality_state}</dd>
                </>
              )}
              {cell.exclusion_reason && (
                <>
                  <dt className="text-muted-foreground">Why excluded</dt>
                  <dd>{cell.exclusion_reason.replace(/_/g, " ")}</dd>
                </>
              )}
              {cell.missing_status && (
                <>
                  <dt className="text-muted-foreground">Acquisition</dt>
                  <dd className="capitalize">{cell.missing_status.replace(/_/g, " ")}</dd>
                </>
              )}
              {cell.length_ms ? (
                <>
                  <dt className="text-muted-foreground">Length</dt>
                  <dd className="tabular-nums">
                    {Math.floor(cell.length_ms / 60000)}:{String(Math.round((cell.length_ms % 60000) / 1000)).padStart(2, "0")}
                  </dd>
                </>
              ) : null}
            </dl>
            {row.album_id && (
              <p className="text-sm">
                <Link href={`/albums/${row.album_id}`} className="underline underline-offset-4">
                  Open the album
                </Link>
              </p>
            )}
          </>
        )}
      </DialogContent>
    </Dialog>
  );
}

/** §51.27: the collection as a matrix (or lists), with a legend, filters by release type and completion, and pages. */
export function CollectionMatrix({ id }: { id: UUID }) {
  const phone = usePhone();
  const [picked, setPicked] = useState<"grid" | "list" | "table" | null>(null);
  const view = picked ?? (phone ? "list" : "grid");
  const [releaseType, setReleaseType] = useState("all");
  const [status, setStatus] = useState<"all" | "complete" | "incomplete">("all");
  const [inspected, setInspected] = useState<{ row: MatrixRow; cell: MatrixCell } | null>(null);
  const params: MatrixParams = { limit: PAGE, ...(releaseType !== "all" ? { release_type: releaseType } : {}), ...(status !== "all" ? { status } : {}) };
  const matrix = useInfiniteQuery({
    queryKey: experienceKeys.matrix(id, params),
    queryFn: ({ pageParam }) => experienceApi.matrix(id, { ...params, cursor: pageParam }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
    placeholderData: keepPreviousData,
  });
  const rows = useMemo(() => matrix.data?.pages.flatMap((p) => p.rows) ?? [], [matrix.data]);
  const columns = Math.max(0, ...(matrix.data?.pages.map((p) => p.columns) ?? [0]));
  const types = matrix.data?.pages[0]?.release_types ?? [];
  const counts = stateCounts(rows);
  if (matrix.isPending) return <ListSkeleton rows={4} />;
  if (matrix.isError) return <ErrorState error={matrix.error} title="Couldn’t load the matrix" onRetry={() => void matrix.refetch()} />;
  const total = matrix.data.pages[0]?.total_rows ?? 0;
  return (
    <section aria-label="Matrix" className="grid min-w-0 gap-3" data-testid="collection-matrix">
      <div className="flex flex-wrap items-end gap-2">
        <SelectField
          aria-label="Release type"
          className="w-44"
          value={releaseType}
          onValueChange={setReleaseType}
          options={[{ value: "all", label: "All release types" }, ...types.map((t) => ({ value: t, label: t.replace(/_/g, " ").replace(/^./, (c) => c.toUpperCase()) }))]}
        />
        <SelectField
          aria-label="Completion"
          className="w-44"
          value={status}
          onValueChange={setStatus}
          options={[
            { value: "all", label: "Complete and incomplete" },
            { value: "complete", label: "Complete" },
            { value: "incomplete", label: "Incomplete" },
          ]}
        />
        <div className="ml-auto flex gap-1" role="group" aria-label="Show as">
          <Button variant={view === "grid" ? "secondary" : "ghost"} size="sm" aria-pressed={view === "grid"} onClick={() => setPicked("grid")} data-testid="matrix-view-grid">
            <Grid3x3 aria-hidden /> Matrix
          </Button>
          <Button variant={view === "list" ? "secondary" : "ghost"} size="sm" aria-pressed={view === "list"} onClick={() => setPicked("list")} data-testid="matrix-view-list">
            <List aria-hidden /> List
          </Button>
          <Button variant={view === "table" ? "secondary" : "ghost"} size="sm" aria-pressed={view === "table"} onClick={() => setPicked("table")} data-testid="matrix-view-table">
            <Table2 aria-hidden /> Table
          </Button>
        </div>
      </div>
      <ul className="flex flex-wrap gap-x-4 gap-y-1 text-xs" aria-label="What the symbols mean" data-testid="matrix-legend">
        {(Object.keys(CELL_STATES) as CellState[])
          .filter((s) => s !== "not_available" || counts[s])
          .map((s) => (
            <li key={s} className="flex items-center gap-1.5">
              <span aria-hidden className={cn("grid size-5 place-items-center rounded border font-semibold", STATE_CLASSES[s])}>
                {CELL_STATES[s].symbol}
              </span>
              {CELL_STATES[s].label}
              {counts[s] ? <span className="tabular-nums text-muted-foreground">({counts[s]})</span> : null}
            </li>
          ))}
      </ul>
      {rows.length === 0 ? (
        <EmptyState
          icon={Table2}
          title={releaseType !== "all" || status !== "all" ? "No release matches these filters" : "Nothing to show yet"}
          description="Releases appear here once the collection’s recordings are known (after a check of the catalog and your library)."
        />
      ) : view === "grid" ? (
        <MatrixGrid rows={rows} columns={columns} onInspect={(row, cell) => setInspected({ row, cell })} />
      ) : view === "table" ? (
        <MatrixTable rows={rows} onInspect={(row, cell) => setInspected({ row, cell })} />
      ) : (
        <MatrixList rows={rows} onInspect={(row, cell) => setInspected({ row, cell })} />
      )}
      <div className="flex flex-wrap items-center gap-3 text-sm text-muted-foreground">
        <span>
          {rows.length.toLocaleString("en-US")} of {total.toLocaleString("en-US")} releases
        </span>
        {matrix.hasNextPage && (
          <Button variant="outline" size="sm" onClick={() => void matrix.fetchNextPage()} disabled={matrix.isFetchingNextPage}>
            {matrix.isFetchingNextPage ? "Loading…" : "Show more releases"}
          </Button>
        )}
      </div>
      <CellDialog open={inspected !== null} row={inspected?.row ?? null} cell={inspected?.cell ?? null} onClose={() => setInspected(null)} />
    </section>
  );
}
