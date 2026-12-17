"use client";

/**
 * Sonara Blend (Phase 42), W3: W3's panels on a Blend's Overview: musical compatibility in a sentence, the newest Blend
 * Rewind, the last milestone and an open challenge. Each links to its page once that page is built, shows nothing while
 * it loads or when there's nothing to say, and says so in one line when it couldn't load.
 */
import { useQuery } from "@tanstack/react-query";
import { CalendarRange, Gamepad2, Milestone, Users } from "lucide-react";
import Link from "next/link";
import type { ReactNode } from "react";
import { isApiError } from "@/lib/api/errors";
import { retryBlends } from "@/lib/blend/api";
import { challengeKeys, challengeProgress, challengesApi, closesText } from "@/lib/blend/challenges";
import { compatibilityApi, compatibilityKeys, scoreText } from "@/lib/blend/compatibility";
import { dayText, historyApi, historyKeys, newestRecap, recapPath } from "@/lib/blend/history";
import { blendHref, blendPageBuilt } from "@/lib/blend/nav";
import type { BlendDetail } from "@/lib/blend/types";

function Panel({ icon: Icon, title, children, href, linkText, testId }: { icon: typeof Users; title: string; children: ReactNode; href?: string | null; linkText?: string; testId: string }) {
  return (
    <section aria-label={title} className="flex min-w-0 items-start gap-3 rounded-xl border p-4" data-testid={testId}>
      <Icon aria-hidden className="mt-0.5 size-5 shrink-0 text-muted-foreground" />
      <div className="grid min-w-0 gap-1 text-sm">
        <h2 className="font-medium">{title}</h2>
        <div className="text-pretty">{children}</div>
        {href && linkText && (
          <Link href={href} className="w-fit rounded-sm font-medium underline underline-offset-4 outline-none focus-visible:ring-2 focus-visible:ring-ring">
            {linkText}
          </Link>
        )}
      </div>
    </section>
  );
}

/** One quiet line when a panel couldn't load (not for Blend being off: the page says that). */
function Failed({ what, error }: { what: string; error: unknown }) {
  if (isApiError(error) && (error.code === "blends_disabled" || error.status === 403 || error.status === 404)) return null;
  return <p className="text-sm text-muted-foreground">{what} couldn’t be loaded{isApiError(error) && error.status === 0 ? " while you’re offline" : ""}.</p>;
}

export function CompatibilitySentence({ blend }: { blend: BlendDetail }) {
  const query = useQuery({ queryKey: compatibilityKeys.score(blend.id), queryFn: () => compatibilityApi.get(blend.id), retry: retryBlends });
  if (query.isPending) return null;
  if (query.isError) return <Failed what="Musical compatibility" error={query.error} />;
  const c = query.data;
  const text =
    c.score !== null
      ? `${scoreText(c.score)}: how alike your music is.${c.compared < c.participants ? ` ${c.compared} of ${c.participants} participants are in it.` : ""}`
      : (c.reason?.message ?? "There isn’t a score yet.");
  return (
    <Panel
      icon={Users}
      title="Musical compatibility"
      href={blendPageBuilt("compatibility") ? blendHref(blend.id, "/compatibility") : null}
      linkText="What you have in common"
      testId="overview-compatibility"
    >
      {text}
    </Panel>
  );
}

export function NewestRecap({ blend }: { blend: BlendDetail }) {
  const query = useQuery({ queryKey: historyKeys.recaps(blend.id), queryFn: () => historyApi.recaps(blend.id), retry: retryBlends });
  if (query.isPending) return null;
  if (query.isError) return <Failed what="Blend Rewind" error={query.error} />;
  const recap = newestRecap(query.data.items);
  if (!recap) return null;
  return (
    <Panel
      icon={CalendarRange}
      title="Blend Rewind"
      href={blendPageBuilt("history") ? recapPath(blend.id, recap.kind, recap.period_key) : null}
      linkText={`Open ${recap.label}`}
      testId="overview-recap"
    >
      {recap.label}
      {recap.plays > 0 ? `: ${recap.plays.toLocaleString("en-US")} ${recap.plays === 1 ? "play" : "plays"} together.` : "."}
    </Panel>
  );
}

export function LastMilestone({ blend }: { blend: BlendDetail }) {
  const query = useQuery({ queryKey: historyKeys.evolution(blend.id), queryFn: () => historyApi.evolution(blend.id), retry: retryBlends });
  if (query.isPending) return null;
  if (query.isError) return <Failed what="The last milestone" error={query.error} />;
  const last = [...query.data.milestones].sort((a, b) => (a.day < b.day ? 1 : -1))[0];
  if (!last) return null;
  return (
    <Panel icon={Milestone} title="Milestone" href={blendPageBuilt("history") ? blendHref(blend.id, "/history") : null} linkText="How the Blend changed" testId="overview-milestone">
      {last.text} <span className="text-muted-foreground">({dayText(last.day)})</span>
    </Panel>
  );
}

export function OpenChallenge({ blend }: { blend: BlendDetail }) {
  const query = useQuery({ queryKey: challengeKeys.list(blend.id, "open"), queryFn: () => challengesApi.list(blend.id, "open"), retry: retryBlends });
  if (query.isPending) return null;
  if (query.isError) return <Failed what="The challenges" error={query.error} />;
  const open = query.data.items[0];
  if (!open) return null;
  const more = query.data.items.length - 1;
  return (
    <Panel
      icon={Gamepad2}
      title="Challenge"
      href={blendPageBuilt("challenges") ? blendHref(blend.id, `/challenges/${open.id}`) : null}
      linkText={open.mine ? "Continue" : "Take part"}
      testId="overview-challenge"
    >
      {open.label}: {[challengeProgress(open), closesText(open)].filter(Boolean).join(" · ")}.{more > 0 ? ` ${more === 1 ? "1 more is" : `${more} more are`} open.` : ""}
    </Panel>
  );
}
