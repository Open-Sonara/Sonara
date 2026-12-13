"use client";

/**
 * Sonara Time Machine (Phase 41): W3's Overview panels, by server block name. `era_highlights` (order 60): how many
 * listening eras there are, the one you're in, the latest ones and the proposals waiting for you. `memories` (order 80):
 * how many memories and life chapters you wrote, memories dated on this day in earlier years and the next reminder.
 */
import Link from "next/link";
import { Button } from "@/components/ui/button";
import { ERA_STATUS_LABELS, eraSpan, type EraAnalysis, type EraStatus } from "@/lib/timemachine/eras";
import { countLabel, formatDay } from "@/lib/timemachine/format";
import type { MemoryDate } from "@/lib/timemachine/memories";
import { timeMachinePageBuilt } from "@/lib/timemachine/nav";
import type { LocalDay } from "@/lib/timemachine/types";
import { Panel } from "./panel";
import { panel, type OverviewPanel, type OverviewPanelProps } from "./types";

interface EraShort {
  id: string;
  spec: string;
  title: string;
  start_day: LocalDay;
  end_day: LocalDay;
  origin: "detected" | "user";
  status: EraStatus;
}

export interface EraHighlightsBlock {
  count: number;
  proposed: number;
  current: EraShort | null;
  latest: EraShort;
  recent: EraShort[];
  analysis: EraAnalysis | null;
}

export interface MemoriesBlock {
  memories: number;
  chapters: number;
  next_reminder: { memory_id: string; remind_on: LocalDay; title: string } | null;
  on_this_day: { memory_id: string; title: string; date: MemoryDate | null; years_ago: number }[];
}

function SectionLink({ href, children }: { href: string; children: string }) {
  return (
    <Button asChild variant="ghost" size="sm">
      <Link href={href}>{children}</Link>
    </Button>
  );
}

function EraHighlights({ data }: OverviewPanelProps<EraHighlightsBlock>) {
  if (!data || data.count === 0) return null;
  const built = timeMachinePageBuilt("eras");
  const recent = data.recent.filter((e) => e.id !== data.current?.id);
  const eraLink = (e: EraShort) =>
    built ? (
      <Link href={`/time-machine/eras/${e.id}`} className="rounded font-medium underline-offset-4 outline-none hover:underline focus-visible:ring-2 focus-visible:ring-ring">
        {e.title}
      </Link>
    ) : (
      <span className="font-medium">{e.title}</span>
    );
  return (
    <Panel title="Listening eras" testId="timemachine-era-highlights" action={built ? <SectionLink href="/time-machine/eras">All eras</SectionLink> : undefined}>
      {data.current && (
        <p className="text-sm">
          You’re in {eraLink(data.current)} <span className="text-muted-foreground">(since {formatDay(data.current.start_day)})</span>.
        </p>
      )}
      {recent.length > 0 && (
        <ul className="grid gap-1.5 text-sm" aria-label="Latest eras">
          {recent.map((e) => (
            <li key={e.id} className="flex flex-wrap items-baseline gap-x-2">
              {eraLink(e)}
              <span className="text-muted-foreground">
                {eraSpan(e)} · {ERA_STATUS_LABELS[e.status]}
              </span>
            </li>
          ))}
        </ul>
      )}
      <p className="text-sm text-muted-foreground">
        {countLabel(data.count, "era")}
        {data.proposed > 0 ? `, ${data.proposed.toLocaleString("en-US")} proposed and waiting for you to keep or change` : ""}.
        {data.analysis?.stale ? " Your history changed since the last analysis." : ""}
      </p>
    </Panel>
  );
}

function Memories({ data }: OverviewPanelProps<MemoriesBlock>) {
  if (!data || (data.memories === 0 && data.chapters === 0)) return null;
  const memoriesBuilt = timeMachinePageBuilt("memories");
  const chaptersBuilt = timeMachinePageBuilt("chapters");
  const memoryLink = (id: string, title: string) =>
    memoriesBuilt ? (
      <Link href={`/time-machine/memories/${id}`} className="rounded font-medium underline-offset-4 outline-none hover:underline focus-visible:ring-2 focus-visible:ring-ring">
        {title}
      </Link>
    ) : (
      <span className="font-medium">{title}</span>
    );
  return (
    <Panel title="Memories and life chapters" testId="timemachine-memories-panel" action={memoriesBuilt ? <SectionLink href="/time-machine/memories">All memories</SectionLink> : undefined}>
      {data.on_this_day.length > 0 && (
        <div className="grid gap-1.5">
          <p className="text-sm font-medium">On this day</p>
          <ul className="grid gap-1 text-sm">
            {data.on_this_day.map((m) => (
              <li key={m.memory_id} className="flex flex-wrap items-baseline gap-x-2">
                {memoryLink(m.memory_id, m.title)}
                <span className="text-muted-foreground">{m.years_ago === 1 ? "a year ago" : `${m.years_ago.toLocaleString("en-US")} years ago`}</span>
              </li>
            ))}
          </ul>
        </div>
      )}
      {data.next_reminder && (
        <p className="text-sm">
          Next reminder: {memoryLink(data.next_reminder.memory_id, data.next_reminder.title)} <span className="text-muted-foreground">on {formatDay(data.next_reminder.remind_on, "long")}</span>
        </p>
      )}
      <p className="text-sm text-muted-foreground">
        {countLabel(data.memories, "memory", "memories")} · {countLabel(data.chapters, "life chapter")}
      </p>
      {chaptersBuilt && (
        <div>
          <SectionLink href="/time-machine/chapters">Life chapters</SectionLink>
        </div>
      )}
    </Panel>
  );
}

export const PANELS: Record<string, OverviewPanel> = {
  era_highlights: panel<EraHighlightsBlock>(EraHighlights),
  memories: panel<MemoriesBlock>(Memories),
};
