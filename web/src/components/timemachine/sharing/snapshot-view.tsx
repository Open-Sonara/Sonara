"use client";

/**
 * Sonara Time Machine (Phase 41), W3: a share snapshot as people read it. The share dialog's preview and the
 * "Shared with me" page use this same view, so the owner sees exactly what recipients will see (recipients may also
 * see some names replaced, when their own restrictions hide a recording, album or artist). Read-only: nothing here
 * plays, edits or links into the owner's library.
 */
import { EyeOff } from "lucide-react";
import { useId, useMemo, type ReactNode } from "react";
import type { Snapshot } from "@/lib/timemachine/shares";
import { snapshotModel, type SnapshotModel } from "@/lib/timemachine/snapshots";
import { cn } from "@/lib/utils";

export interface SnapshotViewProps {
  snapshot: Snapshot | null | undefined;
  /** The share's title (used when the snapshot carries none). */
  title: string;
  /** Who wrote a memory: a name, or null for "you". */
  owner?: string | null;
  /** Recordings, albums or artists the reader's restrictions hide. */
  hidden?: number;
  /** The level of the title heading (sections are one below). */
  level?: 2 | 3 | 4;
  /** Rows shown per section before the rest is folded away. */
  rowsShown?: number;
  className?: string;
  testId?: string;
}

function Heading({ level, id, className, children }: { level: number; id?: string; className?: string; children: ReactNode }) {
  const Tag = (level <= 2 ? "h2" : level === 3 ? "h3" : level === 4 ? "h4" : "h5") as "h2";
  return (
    <Tag id={id} className={className}>
      {children}
    </Tag>
  );
}

function Rows({ rows }: { rows: SnapshotModel["sections"][number]["rows"] }) {
  return (
    <ol className="grid gap-1.5">
      {rows.map((r, i) => (
        <li key={i} className={cn("grid min-w-0 gap-0.5 rounded-lg border bg-background/40 px-3 py-2 text-sm", r.hidden && "border-dashed")} data-testid="snapshot-row">
          <span className={cn("flex min-w-0 items-center gap-1.5 font-medium", r.hidden && "font-normal text-muted-foreground")}>
            {r.hidden && <EyeOff className="size-3.5 shrink-0" aria-hidden />}
            <span className="min-w-0 break-words">{r.label}</span>
          </span>
          {r.detail && <span className="min-w-0 break-words text-xs text-muted-foreground">{r.detail}</span>}
        </li>
      ))}
    </ol>
  );
}

export function SnapshotView({ snapshot, title, owner = null, hidden = 0, level = 3, rowsShown = 10, className, testId = "snapshot-view" }: SnapshotViewProps) {
  const model = useMemo(() => snapshotModel(snapshot, title), [snapshot, title]);
  const titleId = useId();
  return (
    <article aria-labelledby={titleId} className={cn("grid min-w-0 gap-4", className)} data-testid={testId} data-kind={model.kind}>
      <header className="grid gap-1">
        <p className="text-xs font-semibold tracking-[0.08em] text-muted-foreground uppercase">{model.kindLabel}</p>
        <Heading level={level} id={titleId} className="text-lg font-semibold tracking-tight break-words">
          {model.title}
        </Heading>
        {model.subtitle && <p className="text-sm text-muted-foreground">{model.subtitle}</p>}
        {model.writtenByOwner && <p className="text-sm text-muted-foreground">Written by {owner ?? "you"}</p>}
      </header>
      {model.note && (
        <blockquote className="rounded-xl border-l-4 border-l-brand bg-muted/40 px-4 py-3 text-sm whitespace-pre-wrap break-words" data-testid="snapshot-note">
          {model.note}
        </blockquote>
      )}
      {model.tags.length > 0 && (
        <ul className="flex flex-wrap gap-1.5" aria-label="Tags">
          {model.tags.map((t) => (
            <li key={t} className="rounded-full border px-2 py-0.5 text-xs text-muted-foreground">
              {t}
            </li>
          ))}
        </ul>
      )}
      {model.facts.length > 0 && (
        <dl className="grid grid-cols-1 gap-x-6 gap-y-2 text-sm min-[420px]:grid-cols-2 sm:grid-cols-3">
          {model.facts.map((f) => (
            <div key={f.label} className="grid gap-0.5">
              <dt className="text-muted-foreground">{f.label}</dt>
              <dd className="font-medium break-words">{f.value}</dd>
            </div>
          ))}
        </dl>
      )}
      {model.sections.map((s) => {
        const shown = s.rows.slice(0, rowsShown);
        const rest = s.rows.slice(rowsShown);
        return (
          <section key={s.title} className="grid gap-2">
            <Heading level={level + 1} className="text-sm font-semibold">
              {s.title}
            </Heading>
            <Rows rows={shown} />
            {rest.length > 0 && (
              <details className="grid gap-2">
                <summary className="flex min-h-6 cursor-pointer items-center rounded text-sm text-muted-foreground outline-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring">
                  Show {rest.length.toLocaleString("en-US")} more
                </summary>
                <div className="pt-2">
                  <Rows rows={rest} />
                </div>
              </details>
            )}
          </section>
        );
      })}
      {model.sections.length === 0 && !model.note && model.facts.length === 0 && <p className="text-sm text-muted-foreground">There’s nothing more in this share.</p>}
      {hidden > 0 && (
        <p className="flex items-start gap-2 text-sm text-muted-foreground" data-testid="snapshot-hidden">
          <EyeOff className="mt-0.5 size-4 shrink-0" aria-hidden />
          {hidden === 1 ? "1 recording, album, artist or song is hidden because your account can’t access it." : `${hidden.toLocaleString("en-US")} recordings, albums, artists or songs are hidden because your account can’t access them.`}
        </p>
      )}
      {model.warnings.length > 0 && (
        <ul className="grid gap-1 text-sm text-muted-foreground" aria-label="What may be incomplete">
          {model.warnings.map((w) => (
            <li key={w}>{w}</li>
          ))}
        </ul>
      )}
    </article>
  );
}
