"use client";

/**
 * Sonara Quality (Phase 36), QU: Available upgrades (`/quality/upgrades`): better files Sonara found for recordings —
 * downloads from authorized sources, other files in the library, better copies that are other tracks, files the
 * Inbox held — and the ones it found but set aside, with why.
 */
import { ArrowUpCircle, ClipboardCheck } from "lucide-react";
import Link from "next/link";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { upgradeKeys, upgradesApi, type CandidateListParams } from "@/lib/quality/upgrades";
import { CandidateActions } from "./candidate-actions";
import { CandidateItem } from "./candidate-item";
import { CandidateList } from "./candidate-list";

type Tab = "found" | "excluded" | "all";
const TABS: { value: Tab; label: string; params: CandidateListParams }[] = [
  { value: "found", label: "Available", params: { state: "found" } },
  { value: "excluded", label: "Set aside", params: { state: "excluded" } },
  { value: "all", label: "Everything", params: { open_only: false } },
];

export function AvailableUpgrades() {
  const [tab, setTab] = useState<Tab>("found");
  const params = TABS.find((t) => t.value === tab)?.params ?? {};
  return (
    <section className="grid min-w-0 gap-4" aria-labelledby="upgrades-heading" data-testid="available-upgrades">
      <div className="flex min-w-0 flex-wrap items-end justify-between gap-3">
        <div className="grid gap-1">
          <h2 id="upgrades-heading" className="text-lg font-semibold">
            Available upgrades
          </h2>
          <p className="max-w-3xl text-sm text-pretty text-muted-foreground">
            Better files of your recordings. A source’s quality is what it claims until the file is downloaded and measured; an upgrade replaces audio only after it’s verified, and the old file stays in a backup.
          </p>
        </div>
        <Button size="sm" variant="outline" asChild>
          <Link href="/quality/reviews">
            <ClipboardCheck aria-hidden /> Review queue
          </Link>
        </Button>
      </div>
      <Tabs value={tab} onValueChange={(v) => setTab(v as Tab)} className="grid min-w-0 gap-4">
        <TabsList aria-label="Which candidates">
          {TABS.map((t) => (
            <TabsTrigger key={t.value} value={t.value}>
              {t.label}
            </TabsTrigger>
          ))}
        </TabsList>
        <TabsContent value={tab} className="grid min-w-0 gap-3">
          <CandidateList
            queryKey={upgradeKeys.list(params)}
            fetchPage={(cursor) => upgradesApi.list({ ...params, cursor, limit: 50 })}
            label="Upgrade candidates"
            errorTitle="Couldn’t load the upgrades"
            empty={{
              icon: ArrowUpCircle,
              title: tab === "excluded" ? "Nothing set aside" : "No upgrades available",
              description:
                tab === "excluded"
                  ? "Other recordings (covers, live versions, remixes, edits) and files that aren’t better under the quality profile show up here, with why."
                  : "Search for an upgrade from a recording’s Quality section, or watch it on the Quality watchlist: what Sonara finds appears here.",
            }}
            render={(c) => <CandidateItem key={c.id} candidate={c} showTrack actions={<CandidateActions candidate={c} review={c.state === "review"} />} />}
          />
        </TabsContent>
      </Tabs>
    </section>
  );
}
