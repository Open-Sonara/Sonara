"use client";

/**
 * Sonara Time Machine (Phase 41): W2's Overview panels, by server block name. W2 owns this file. `rediscovered`: one
 * featured forgotten favorite (only ones Sonara is sure about, the same all day) and the favorites Time Machine showed
 * you that you played again in the last 90 days, with a link to Forgotten favorites.
 */
import Link from "next/link";
import { forgottenLine, type ForgottenItem } from "@/lib/timemachine/forgotten";
import { countLabel } from "@/lib/timemachine/format";
import { timeMachinePageBuilt } from "@/lib/timemachine/nav";
import { ItemActions } from "../shared/item-actions";
import { ItemList } from "../shared/item-list";
import { Panel } from "./panel";
import { panel, type OverviewPanel, type OverviewPanelProps } from "./types";

export interface RediscoveredBlock {
  recent: ForgottenItem[];
  recent_total: number;
  featured: ForgottenItem | null;
  candidates: number;
}

function RediscoveredPanel({ data }: OverviewPanelProps<RediscoveredBlock>) {
  const recent = data.recent ?? [];
  if (!data.featured && recent.length === 0) return null;
  const link = timeMachinePageBuilt("forgotten") ? (
    <Link href="/time-machine/forgotten" className="text-sm font-medium underline underline-offset-4" data-testid="timemachine-rediscovered-link">
      {data.candidates > 0 ? `All ${countLabel(data.candidates, "forgotten favorite")}` : "Forgotten favorites"}
    </Link>
  ) : undefined;
  return (
    <Panel title="Forgotten favorites" testId="timemachine-rediscovered" action={link}>
      {data.featured && (
        <div className="grid min-w-0 gap-2">
          <p className="text-sm text-muted-foreground">One you played a lot and not for a long time:</p>
          <ItemList items={[data.featured]} label="A forgotten favorite" contextId="overview:forgotten" numbering="index" selectable={false} evidence={(item) => forgottenLine(item)} />
        </div>
      )}
      {recent.length > 0 && (
        <div className="grid min-w-0 gap-2">
          <p className="text-sm text-muted-foreground">
            {data.recent_total === 1 ? "You played one of them again recently:" : `You played ${data.recent_total.toLocaleString("en-US")} of them again in the last 90 days:`}
          </p>
          <ItemActions items={recent} label="Played again" contextId="overview:rediscovered" save={false} />
          <ItemList items={recent} label="Forgotten favorites you played again" contextId="overview:rediscovered" numbering="index" selectable={false} evidence={(item) => forgottenLine(item)} />
        </div>
      )}
    </Panel>
  );
}

export const PANELS: Record<string, OverviewPanel> = {
  rediscovered: panel<RediscoveredBlock>(RediscoveredPanel),
};
