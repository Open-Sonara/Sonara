"use client";

/**
 * Sonara Quality (Phase 36), QU: the Quality review queue (`/quality/reviews`): candidates a person decides on —
 * uncertain matches, version markers Sonara can't place, other masterings and mixes (never replaced automatically),
 * profiles asking for approval, fallbacks below the preferred quality, and Inbox files held for review. Oldest first.
 */
import { ClipboardCheck } from "lucide-react";
import { useState } from "react";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { REVIEW_REASON_LABELS, upgradeKeys, upgradesApi, type ReviewReason } from "@/lib/quality/upgrades";
import { CandidateActions } from "./candidate-actions";
import { CandidateItem } from "./candidate-item";
import { CandidateList } from "./candidate-list";

const REASONS: ReviewReason[] = ["low_confidence", "version", "mastering_different", "profile", "ask_before_fallback", "inbox"];

export function QualityReviewQueue() {
  const [tab, setTab] = useState<ReviewReason | "all">("all");
  const reason = tab === "all" ? undefined : tab;
  return (
    <section className="grid min-w-0 gap-4" aria-labelledby="quality-review-heading" data-testid="quality-reviews">
      <div className="grid gap-1">
        <h2 id="quality-review-heading" className="text-lg font-semibold">
          Review queue
        </h2>
        <p className="max-w-3xl text-sm text-pretty text-muted-foreground">
          Upgrade candidates Sonara won’t act on without a person: matches it isn’t sure of, other masterings or mixes, and files the quality profile asks about. Approving starts the verified upgrade; keeping both adds the file without replacing anything.
        </p>
      </div>
      <Tabs value={tab} onValueChange={(v) => setTab(v as ReviewReason | "all")} className="grid min-w-0 gap-4">
        <div className="-mx-1 overflow-x-auto px-1">
          <TabsList aria-label="Why it waits">
            <TabsTrigger value="all">Everything</TabsTrigger>
            {REASONS.map((r) => (
              <TabsTrigger key={r} value={r}>
                {REVIEW_REASON_LABELS[r]}
              </TabsTrigger>
            ))}
          </TabsList>
        </div>
        <TabsContent value={tab} className="grid min-w-0 gap-3">
          <CandidateList
            queryKey={upgradeKeys.reviews({ reason })}
            fetchPage={(cursor) => upgradesApi.reviews({ reason, cursor, limit: 50 })}
            label="Waiting for a decision"
            errorTitle="Couldn’t load the review queue"
            empty={{ icon: ClipboardCheck, title: "Nothing to review", description: "When an upgrade candidate needs a person’s decision, it waits here." }}
            render={(c) => <CandidateItem key={c.id} candidate={c} showTrack testId="quality-review-item" actions={<CandidateActions candidate={c} review />} />}
          />
        </TabsContent>
      </Tabs>
    </section>
  );
}
