"use client";

import Link from "next/link";
import { ArrowLeft } from "lucide-react";
import { Button } from "@/components/ui/button";
import { FEATURES, phaseLabel, type FeatureKey } from "@/lib/features";

/** Honest "not available yet" page for features delivered in later phases. */
export function UnavailableFeature({ feature: key }: { feature: FeatureKey }) {
  const feature = FEATURES[key];
  const Icon = feature.icon;
  return (
    <section className="grid min-h-[60vh] place-items-center py-10" aria-labelledby="unavailable-title">
      <div className="grid max-w-md justify-items-center gap-5 text-center">
        <span className="grid size-14 place-items-center rounded-2xl border bg-card text-muted-foreground">
          <Icon className="size-6" aria-hidden />
        </span>
        <div className="grid gap-2">
          <p className="text-xs font-semibold uppercase tracking-[0.1em] text-brand-text">
            {feature.phase !== null ? phaseLabel(feature.phase) : "Available"}
          </p>
          <h1 id="unavailable-title" className="text-2xl font-semibold tracking-tight">
            {feature.label} isn’t available yet
          </h1>
          <p className="text-sm text-muted-foreground text-pretty">{feature.description}</p>
          <p className="text-sm text-muted-foreground text-pretty">
            This build of Sonara covers first-run setup, accounts, settings and server administration.
          </p>
        </div>
        <Button asChild variant="outline">
          <Link href="/">
            <ArrowLeft aria-hidden /> Back to Home
          </Link>
        </Button>
      </div>
    </section>
  );
}
