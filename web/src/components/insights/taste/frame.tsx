"use client";

/** Sonara Insights (Phase 43): what the pages about taste share: their tabs, the days they are about, and how plays count. */
import { useSearchParams } from "next/navigation";
import type { ReactNode } from "react";
import { PageIntro } from "@/components/settings/settings-section";
import { Segmented } from "@/components/settings/storage/storage-parts";
import { keepPeriod } from "@/lib/insights/period";
import { useInsightsStatus } from "@/lib/insights/use-insights";
import { TASTE_VIEWS, type TasteViewKey } from "@/lib/insights/w2/taste";
import type { NotMeasured, Weight } from "@/lib/insights/w2/types";
import { NoHistory } from "../parts";
import { InsightsToolbar } from "../toolbar";
import type { InsightsView } from "../use-view";
import { PageTabs, Part } from "../w2/parts";
import type { Address } from "../w2/use-address";

/** The frame of one page about taste. `controls`: choices of that page, beside its days. */
export function TasteFrame({ current, description, view, compare = true, controls, actions, children }: { current: TasteViewKey; description: string; view: InsightsView; compare?: boolean; controls?: ReactNode; actions?: ReactNode; children: ReactNode }) {
  const status = useInsightsStatus().data;
  const kept = keepPeriod(useSearchParams());
  if (status && status.history.first_day === null) return <NoHistory status={status} />;
  return (
    <div className="grid min-w-0 grid-cols-1 gap-6" data-testid={`insights-taste-${current}`}>
      <PageIntro title="Taste" description={description} actions={actions} />
      <PageTabs label="Taste" current={current} tabs={TASTE_VIEWS.map((v) => ({ key: v.key, label: v.label, href: `${v.href}${kept}` }))} />
      <div className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-3">
        <div className="w-full min-w-0 sm:w-auto">
          <InsightsToolbar view={view} compare={compare} filters={false} />
        </div>
        {controls}
      </div>
      {children}
    </div>
  );
}

const WEIGHTS: { value: Weight; label: string }[] = [
  { value: "plays", label: "Plays" },
  { value: "time", label: "Time" },
];

/** What makes one song count more than another: how often it was played, or for how long. */
export function WeightChoice({ address, usual }: { address: Address; usual: Weight }) {
  const value = weightOf(address, usual);
  return (
    <span className="flex items-center gap-2 text-sm">
      <span aria-hidden>Counted by</span>
      <Segmented label="Counted by" value={value} options={WEIGHTS} onChange={(next) => address.set({ weight: next === usual ? null : next })} testId="taste-weight" />
    </span>
  );
}

export function weightOf(address: Address, usual: Weight): Weight {
  const asked = address.get("weight");
  return asked === "plays" || asked === "time" ? asked : usual;
}

/** What Sonara doesn't say about music, and why: so nobody looks for it. */
export function NotSaid({ items }: { items: readonly NotMeasured[] }) {
  if (items.length === 0) return null;
  return (
    <Part title="Not measured" testId="taste-not-measured">
      <dl className="grid gap-2 text-sm">
        {items.map((i) => (
          <div key={i.key}>
            <dt className="inline font-medium">{i.label}: </dt>
            <dd className="inline text-muted-foreground">{i.reason}</dd>
          </div>
        ))}
      </dl>
    </Part>
  );
}
