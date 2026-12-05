"use client";

/**
 * Sonara Watch (Phase 37), WS: the Watch center's pages for monitoring targets: monitored compositions
 * (`/watch/compositions`), discovery searches (`/watch/searches`) and labels, credits, feeds and module types
 * (`/watch/targets`). Each lists the person's targets of a kind with what they found, and starts new ones within the
 * server's caps; a kind this server can't use says why instead of offering a form that would fail.
 */
import { AtSign, Building2, Music2, Puzzle, Rss, Search } from "lucide-react";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { usageText } from "@/lib/watch/sources";
import { TARGET_KIND_LABELS, type TargetKind } from "@/lib/watch/types";
import { cn } from "@/lib/utils";
import { kindInfo, MonitoringNeeded, SourcesIntro, useCanMonitor, useTargetKinds } from "./shared";
import { NewTargetDialog } from "./target-forms";
import { TargetList } from "./target-list";

const NOUNS: Partial<Record<TargetKind, string>> = {
  composition: "compositions",
  search: "searches",
  label: "labels",
  credit_role: "artists’ credits",
  feed: "feeds",
  module: "module targets",
};

/** "3 of 25 labels", or why the kind can't be used here, and the button that starts a new one. */
function KindActions({ kind, action, onStart }: { kind: TargetKind; action: string; onStart: () => void }) {
  const kinds = useTargetKinds();
  const info = kinds.data?.items.filter((k) => k.kind === kind)[0];
  const full = info ? info.count >= info.maximum : false;
  return (
    <div className="grid justify-items-end gap-1">
      <Button onClick={onStart} disabled={!info || !info.available || full}>
        {action}
      </Button>
      {info && (
        <p className="text-right text-xs text-muted-foreground tabular-nums" data-testid={`watch-usage-${kind}`}>
          {info.available ? usageText(info, NOUNS[kind] ?? "targets") + (full ? ": archive one to add another" : "") : info.reason}
        </p>
      )}
    </div>
  );
}

function SinglePage({ kind, title, description, action, empty }: { kind: TargetKind; title: string; description: string; action: string; empty: { icon: typeof Music2; title: string; description: string } }) {
  const [creating, setCreating] = useState(false);
  return (
    <div className="grid min-w-0 gap-4" data-testid={`watch-${kind}-page`}>
      <SourcesIntro title={title} description={description} extra={<KindActions kind={kind} action={action} onStart={() => setCreating(true)} />} />
      <TargetList kind={kind} empty={empty} />
      <NewTargetDialog kind={kind} open={creating} onOpenChange={setCreating} />
    </div>
  );
}

export function CompositionsPage() {
  const canMonitor = useCanMonitor();
  if (!canMonitor) return <MonitoringNeeded />;
  return (
    <SinglePage
      kind="composition"
      title="Monitored compositions"
      description="New covers, remixes, nightcore and other versions of songs you care about, from the music services set up here. Each one is checked to really be a version of the song; versions are never treated as duplicates of the original."
      action="Watch a composition"
      empty={{ icon: Music2, title: "No compositions watched yet", description: "Watch a song to hear about new versions of it. Compositions come from the recording relationships in your library." }}
    />
  );
}

export function SearchesPage() {
  const canMonitor = useCanMonitor();
  if (!canMonitor) return <MonitoringNeeded />;
  return (
    <SinglePage
      kind="search"
      title="Discovery searches"
      description="Saved searches by genre, tag, label or version type. Each runs at most once a day and offers only what’s new to it, a few results at a time."
      action="New search"
      empty={{ icon: Search, title: "No saved searches yet", description: "Save a search to see new releases that match it in your Discovery Inbox." }}
    />
  );
}

const TARGET_TABS: { kind: TargetKind; label: string; action: string; empty: { icon: typeof Music2; title: string; description: string } }[] = [
  { kind: "label", label: "Labels", action: "Watch a label", empty: { icon: Building2, title: "No labels watched yet", description: "Watch a record label to hear about its new releases." } },
  {
    kind: "credit_role",
    label: "Credits",
    action: "Watch credits",
    empty: { icon: AtSign, title: "No credits watched yet", description: "Watch an artist’s credits as a producer, remixer, featured artist and more. Their page’s Watch panel does it in one step." },
  },
  { kind: "feed", label: "Feeds", action: "Add a feed", empty: { icon: Rss, title: "No feeds yet", description: "Add a label’s or artist’s news feed: its posts show up as unconfirmed announcements." } },
  { kind: "module", label: "From modules", action: "Add", empty: { icon: Puzzle, title: "Nothing watched with a module yet", description: "Installed modules can add their own kinds of targets." } },
];

export function TargetsPage() {
  const canMonitor = useCanMonitor();
  const kinds = useTargetKinds(canMonitor);
  const [tab, setTab] = useState<TargetKind>("label");
  const [creating, setCreating] = useState(false);
  if (!canMonitor) return <MonitoringNeeded />;
  const moduleTypes = (kinds.data?.items ?? []).filter((k) => k.kind === "module" && k.module_type);
  const tabs = TARGET_TABS.filter((t) => t.kind !== "module" || moduleTypes.length > 0);
  const current = tabs.find((t) => t.kind === tab) ?? tabs[0];
  const info = current.kind === "module" ? moduleTypes[0] : kindInfo(kinds.data?.items, current.kind);
  const full = info ? info.count >= info.maximum : false;
  return (
    <div className="grid min-w-0 gap-4" data-testid="watch-targets-page">
      <SourcesIntro
        title="Labels, credits and feeds"
        description="Record labels’ releases, an artist’s credits on other releases, news feeds and what installed modules can watch. Many people watching the same thing share one check of it."
      />
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div role="tablist" aria-label="What you watch" className="flex flex-wrap gap-1">
          {tabs.map((t) => (
            <button
              key={t.kind}
              type="button"
              role="tab"
              aria-selected={t.kind === current.kind}
              onClick={() => setTab(t.kind)}
              className={cn(
                "h-9 rounded-lg px-3 text-sm font-medium outline-none transition-colors focus-visible:ring-2 focus-visible:ring-ring",
                t.kind === current.kind ? "bg-accent text-foreground" : "text-muted-foreground hover:bg-accent/60 hover:text-foreground",
              )}
            >
              {t.label}
            </button>
          ))}
        </div>
        <div className="grid justify-items-end gap-1">
          <Button onClick={() => setCreating(true)} disabled={!info || !info.available || full}>
            {current.action}
          </Button>
          {info && (
            <p className="text-right text-xs text-muted-foreground tabular-nums" data-testid={`watch-usage-${current.kind}`}>
              {info.available ? usageText(info, NOUNS[current.kind] ?? "targets") + (full ? ": archive one to add another" : "") : info.reason}
            </p>
          )}
        </div>
      </div>
      <div role="tabpanel" aria-label={current.label}>
        <TargetList
          key={current.kind}
          kind={current.kind}
          empty={current.empty}
          kindLabel={(t) => (t.kind === "module" ? (moduleTypes.find((m) => m.module_type === t.module_type)?.label ?? TARGET_KIND_LABELS.module) : undefined)}
        />
      </div>
      <NewTargetDialog kind={current.kind} open={creating} onOpenChange={setCreating} moduleTypes={moduleTypes} />
    </div>
  );
}
