"use client";

/**
 * Sonara Visualizer (Phase 44): what the timeline editor has to say above the timeline: the song may have changed ("check
 * the timing", with moving everything and choosing another song), somebody saved in between, a draft from an earlier
 * visit, a timeline that isn't yours, and what the server said about the last save.
 */
import { AlertTriangle, History, Info } from "lucide-react";
import { type ReactNode, useState } from "react";
import { Button } from "@/components/ui/button";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { cn } from "@/lib/utils";
import type { TimelineNote, VizTimelineDetail } from "@/lib/viz-app/timelines/api";
import type { Conflict } from "@/lib/viz-app/timelines/use-editor";
import { lengthChange } from "./parts";

export function Notice({ tone = "info", title, children, actions, testId }: { tone?: "info" | "warning"; title: string; children?: ReactNode; actions?: ReactNode; testId?: string }) {
  const Icon = tone === "warning" ? AlertTriangle : Info;
  return (
    <div role={tone === "warning" ? "alert" : "status"} className={cn("grid gap-2 rounded-xl border px-4 py-3 text-sm", tone === "warning" ? "border-warning/40 bg-warning/5" : "bg-muted/40")} data-testid={testId}>
      <div className="flex items-start gap-2.5">
        <Icon aria-hidden className={cn("mt-0.5 size-4 shrink-0", tone === "warning" ? "text-[color-mix(in_oklab,var(--warning)_80%,black)] dark:text-warning" : "text-muted-foreground")} />
        <div className="grid min-w-0 gap-1">
          <p className="font-medium">{title}</p>
          {children && <div className="text-muted-foreground text-pretty">{children}</div>}
        </div>
      </div>
      {actions && <div className="flex flex-wrap gap-2 pl-6.5">{actions}</div>}
    </div>
  );
}

/** "Check the timing": the song is another length (or recording) than the one it was made for. */
export function CheckTimingNotice({ timeline, editable, busy, onShift, onFits, onChooseSong }: { timeline: VizTimelineDetail; editable: boolean; busy: boolean; onShift(seconds: number): void; onFits(): void; onChooseSong(): void }) {
  const [text, setText] = useState("");
  const [error, setError] = useState<string | null>(null);
  const off = timeline.off_ms;
  const shift = () => {
    const n = Number(text.trim().replace(",", "."));
    if (!text.trim() || !Number.isFinite(n) || n === 0) {
      setError("Write how many seconds, like 1.5 or -0.8.");
      return;
    }
    if (Math.abs(n) > 600) {
      setError("At most ten minutes either way.");
      return;
    }
    setError(null);
    onShift(n);
    setText("");
  };
  return (
    <Notice
      tone="warning"
      title="Check the timing"
      testId="viz-timeline-check"
      actions={
        editable && (
          <>
            <Button size="sm" onClick={onFits} disabled={busy || !timeline.track} data-testid="viz-timeline-fits">
              The timing fits
            </Button>
            <Button size="sm" variant="outline" onClick={onChooseSong} disabled={busy}>
              Choose another song
            </Button>
          </>
        )
      }
    >
      <p>
        {off === null
          ? "It was made for a recording that may not be this one, so its moments may come too early or too late."
          : off === 0
            ? "It was made for a recording of the same length that may not be this one: play it and look whether the moments fit."
            : `${lengthChange(off)} Its moments may come too early or too late.`}{" "}
        It doesn’t play by itself until you say the timing fits.
      </p>
      {editable && (
        <div className="mt-2 flex flex-wrap items-end gap-2">
          <FormField label="Move everything by" hint="Seconds; less than 0 is earlier." error={error} className="w-44">
            {(control) => <Input {...control} value={text} inputMode="decimal" onChange={(e) => setText(e.target.value)} onKeyDown={(e) => e.key === "Enter" && shift()} placeholder="0.0" />}
          </FormField>
          <Button size="sm" variant="outline" onClick={shift} className="mb-[1.35rem]">
            Move
          </Button>
        </div>
      )}
    </Notice>
  );
}

export function ConflictNotice({ conflict, busy, onKeepMine, onTakeTheirs, onCopy }: { conflict: Conflict; busy: boolean; onKeepMine(): void; onTakeTheirs(): void; onCopy(): void }) {
  return (
    <Notice
      tone="warning"
      title={conflict.how === "refused" ? "It was saved somewhere else meanwhile" : "It was changed somewhere else"}
      testId="viz-timeline-conflict"
      actions={
        <>
          <Button size="sm" variant="outline" onClick={onTakeTheirs} disabled={busy}>
            Take that version
          </Button>
          <Button size="sm" variant="outline" onClick={onCopy} disabled={busy}>
            Save mine as a copy
          </Button>
          <Button size="sm" variant="ghost" onClick={onKeepMine} disabled={busy}>
            Save mine over it
          </Button>
        </>
      }
    >
      Another tab or device saved this timeline while you changed it here. Your changes aren’t lost: choose which to keep.
    </Notice>
  );
}

export function DraftNotice({ at, onRestore, onDiscard }: { at: number; onRestore(): void; onDiscard(): void }) {
  const when = new Date(at).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
  return (
    <div role="status" className="flex flex-wrap items-center gap-x-3 gap-y-2 rounded-xl border bg-muted/40 px-4 py-2.5 text-sm" data-testid="viz-timeline-draft">
      <History aria-hidden className="size-4 shrink-0 text-muted-foreground" />
      <span className="min-w-0 flex-1">Changes from {when} weren’t saved.</span>
      <Button size="sm" onClick={onRestore}>
        Bring them back
      </Button>
      <Button size="sm" variant="ghost" onClick={onDiscard}>
        Discard
      </Button>
    </div>
  );
}

export function SaveNotes({ notes }: { notes: readonly TimelineNote[] }) {
  if (!notes.length) return null;
  return (
    <Notice title={notes.length === 1 ? "About the last save" : `About the last save (${notes.length})`}>
      <ul className="grid gap-0.5">
        {notes.slice(0, 6).map((n, i) => (
          <li key={i}>{n.message}</li>
        ))}
      </ul>
    </Notice>
  );
}
