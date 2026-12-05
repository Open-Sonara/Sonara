"use client";

/**
 * Sonara Quality (Phase 36), QU: Mastering comparison (`/quality/mastering`): candidates that are the same performance
 * mastered or mixed again. Sonara never swaps a mastering by itself: a person approves the replacement, keeps both
 * files, or rejects it. Files already on the server open side by side in the comparison view; a download's mastering
 * is measured once it's downloaded.
 */
import { Scale } from "lucide-react";
import Link from "next/link";
import { Button } from "@/components/ui/button";
import { compareHref, upgradeKeys, upgradesApi } from "@/lib/quality/upgrades";
import { CandidateActions } from "./candidate-actions";
import { CandidateItem } from "./candidate-item";
import { CandidateList } from "./candidate-list";

export function MasteringList() {
  return (
    <section className="grid min-w-0 gap-4" aria-labelledby="mastering-heading" data-testid="quality-mastering">
      <div className="grid gap-1">
        <h2 id="mastering-heading" className="text-lg font-semibold">
          Mastering comparison
        </h2>
        <p className="max-w-3xl text-sm text-pretty text-muted-foreground">
          Other masterings and mixes of your recordings (remasters, alternate mixes). They’re never replaced automatically. Pin the mastering you want kept from a recording’s Quality section.
        </p>
      </div>
      <CandidateList
        queryKey={upgradeKeys.reviews({ reason: "mastering_different" })}
        fetchPage={(cursor) => upgradesApi.reviews({ reason: "mastering_different", cursor, limit: 50 })}
        label="Other masterings"
        errorTitle="Couldn’t load the masterings"
        empty={{ icon: Scale, title: "No other masterings waiting", description: "When Sonara finds a remaster or another mix of a recording, it waits here for a person to compare and decide." }}
        render={(c) => {
          const href = compareHref(c);
          return (
            <CandidateItem
              key={c.id}
              candidate={c}
              showTrack
              testId="mastering-item"
              actions={
                <div className="grid gap-2">
                  {href ? (
                    <Button size="sm" variant="outline" className="justify-self-start" asChild>
                      <Link href={href}>
                        <Scale aria-hidden /> Compare side by side
                      </Link>
                    </Button>
                  ) : (
                    <p className="text-xs text-muted-foreground">{c.source === "provider" ? "Its mastering is measured once it’s downloaded." : "Nothing to compare side by side yet."}</p>
                  )}
                  <CandidateActions candidate={c} review />
                </div>
              }
            />
          );
        }}
      />
    </section>
  );
}
