"use client";

/**
 * The other way: plays those services have and Sonara doesn't. Sonara Migration reads them, once or on a schedule; this says
 * what there is and leads to it, for people who may use it.
 */
import { useQuery } from "@tanstack/react-query";
import { ChevronRight } from "lucide-react";
import Link from "next/link";
import { SettingsSection } from "@/components/settings/settings-section";
import { Button } from "@/components/ui/button";
import { migrationApi, migrationKeys } from "@/lib/migration/api";
import { BUILT_PAGES } from "@/lib/migration/nav";
import type { SourceView } from "@/lib/migration/types";

/** The services a scrobbling account can be at, as Migration names them. */
const SERVICES = new Set(["listenbrainz", "lastfm"]);

function stateText(source: SourceView): string {
  if (source.state === "error") return source.last_error ? `Connection problem: ${source.last_error}` : "Connection problem";
  return "Connected";
}

export function ComingBack() {
  const sources = useQuery({ queryKey: [...migrationKeys.sources, "list", "scrobbling"], queryFn: () => migrationApi.sources({ limit: 200 }) });
  const found = (sources.data?.items ?? []).filter((s) => SERVICES.has(s.adapter) && s.state !== "disconnected");
  return (
    <SettingsSection
      id="scrobble-incoming"
      title="Plays from these services"
      description="The accounts above only send. To bring in what you listened to elsewhere, connect the service as a source in Migration: it reads your plays once or on a schedule. A play Sonara sent there itself is recognized when it comes back, so it isn’t counted twice."
    >
      <div className="grid min-w-0 gap-3" data-testid="scrobble-incoming">
        {found.length > 0 && (
          <ul className="grid divide-y rounded-xl border" aria-label="Services Sonara reads plays from">
            {found.map((s) => (
              <li key={s.id}>
                <Link
                  href={`/migration/sources/${s.id}`}
                  className="flex min-w-0 items-center gap-3 rounded-xl px-4 py-2.5 text-sm outline-none hover:bg-accent/60 focus-visible:ring-2 focus-visible:ring-ring"
                >
                  <span className="grid min-w-0 flex-1 gap-0.5">
                    <span className="font-medium break-words">{s.name}</span>
                    <span className="text-[0.8rem] break-words text-muted-foreground">{stateText(s)}</span>
                  </span>
                  <ChevronRight className="size-4 shrink-0 text-muted-foreground" aria-hidden />
                </Link>
              </li>
            ))}
          </ul>
        )}
        <div className="flex flex-wrap gap-2">
          <Button asChild size="sm" variant="outline">
            <Link href="/migration/new">Connect a source</Link>
          </Button>
          {BUILT_PAGES.has("sync") && (
            <Button asChild size="sm" variant="ghost">
              <Link href="/migration/sync">Schedules</Link>
            </Button>
          )}
        </div>
        <p className="text-[0.8rem] text-pretty text-muted-foreground">
          ListenBrainz needs only your user name; for a single import, enter it under{" "}
          <Link href="/settings/privacy#history-import" className="font-medium text-brand-text underline underline-offset-4">
            Privacy
          </Link>
          . Last.fm lets an app read plays only when the owner of this server’s API key has Last.fm Pro.
        </p>
      </div>
    </SettingsSection>
  );
}
