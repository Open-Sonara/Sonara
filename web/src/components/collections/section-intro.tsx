import type { ReactNode } from "react";

/** A Collections or Watch page's short intro under its `<h2>`, with room for the person's usage or actions. */
export function SectionIntro({ title, description, extra, testId }: { title: string; description: string; extra?: ReactNode; testId?: string }) {
  return (
    <div className="flex flex-wrap items-end justify-between gap-3" data-testid={testId}>
      <div className="grid max-w-2xl gap-1">
        <h2 className="text-lg font-semibold tracking-tight">{title}</h2>
        <p className="text-sm text-muted-foreground text-pretty">{description}</p>
      </div>
      {extra}
    </div>
  );
}
