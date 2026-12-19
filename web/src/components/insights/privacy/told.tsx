/**
 * Sonara Insights (Phase 43), W5: what a deletion takes along and what it leaves, in the server's words: the same before
 * (a preview) and in the question whether to do it.
 */
import type { ReactNode } from "react";
import type { Gone, Stays } from "@/lib/insights/w5/deleting";

/** A button whose label may need a second line: large text, a narrow phone. */
export const WRAPS = "h-auto min-h-8 max-w-full shrink whitespace-normal";

/** A short list under a small heading, such as “What stays”. */
export function Listed({ title, children, testId }: { title: string; children: ReactNode; testId?: string }) {
  return (
    <div className="grid gap-1" data-testid={testId}>
      <p className="text-xs text-muted-foreground">{title}</p>
      <ul className="grid list-disc gap-1 pl-4 text-pretty">{children}</ul>
    </div>
  );
}

/** What was made from it and goes too. Nothing when there is nothing of that kind. */
export function AlsoGoes({ also, title }: { also: readonly Gone[]; title: string }) {
  const some = also.filter((a) => a.count > 0);
  if (some.length === 0) return null;
  return (
    <Listed title={title} testId="also-goes">
      {some.map((a) => (
        <li key={a.code}>{a.text}</li>
      ))}
    </Listed>
  );
}

/** What doesn't go, and why: with what backups still hold and the files that are somewhere else. */
export function WhatStays({ stays, backups, downloaded }: { stays: readonly Stays[]; backups?: string; downloaded?: string }) {
  if (stays.length === 0 && !backups && !downloaded) return null;
  return (
    <Listed title="What stays" testId="what-stays">
      {stays.map((s) => (
        <li key={s.code}>{s.text}</li>
      ))}
      {backups && <li>{backups}</li>}
      {downloaded && <li>{downloaded}</li>}
    </Listed>
  );
}
