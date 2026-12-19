"use client";

/**
 * Sonara Insights (Phase 43, 58.33): from the days of a page to Time Machine: the soundtracks these days can become, made only
 * when one is chosen, and the same days on its timeline. Nothing is asked before the menu is opened.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CalendarRange, History, ListMusic, Loader2 } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuLabel, DropdownMenuSeparator, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { errorMessage } from "@/lib/api/errors";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { retryInsights } from "@/lib/insights/api";
import type { Period } from "@/lib/insights/types";
import { playedKeys, tasteApi } from "@/lib/insights/w2/api";
import { timeMachineHref } from "@/lib/insights/w2/links";
import { plural } from "@/lib/insights/w2/words";
import { timeMachineKeys } from "@/lib/timemachine/api";
import { generatedMixId, isJobAccepted, type MixConfig, mixesApi, mixPath } from "@/lib/timemachine/mixes";
import { canUseTimeMachine, timeMachinePageBuilt } from "@/lib/timemachine/nav";

export function SoundtrackMenu({ period }: { period: Period }) {
  const router = useRouter();
  const client = useQueryClient();
  const user = useCurrentUser();
  const [open, setOpen] = useState(false);
  const links = useQuery({ queryKey: playedKeys.timeMachine(period), queryFn: () => tasteApi.timeMachine(period), enabled: open, staleTime: 60_000, retry: retryInsights });
  const make = useMutation({
    mutationFn: (config: Record<string, unknown>) => mixesApi.generate(config as unknown as MixConfig),
    onSuccess: (result) => {
      void client.invalidateQueries({ queryKey: timeMachineKeys.mixes });
      const id = generatedMixId(result);
      if (isJobAccepted(result)) toast.success("Making your soundtrack. It’s ready in a moment.");
      if (id) router.push(mixPath(id));
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t make the soundtrack.")),
  });
  if (!canUseTimeMachine(user) || !timeMachinePageBuilt("soundtracks")) return null;
  const data = links.data;
  const basis = data?.basis;
  const timeline = data && timeMachineHref("timeline", `/time-machine/timeline?view=range&from=${data.period.from}&to=${data.period.end}`);
  return (
    <DropdownMenu open={open} onOpenChange={setOpen}>
      <DropdownMenuTrigger asChild>
        <Button variant="outline" size="sm" disabled={make.isPending} data-testid="insights-soundtracks">
          {make.isPending ? <Loader2 className="animate-spin motion-reduce:animate-none" aria-hidden /> : <History aria-hidden />} Time Machine
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="w-80 max-w-[calc(100vw-2rem)]">
        {data?.available ? (
          <>
            <DropdownMenuLabel className="grid gap-0.5">
              Make a soundtrack
              {basis && (
                <span className="text-xs font-normal text-muted-foreground">
                  {data.period.label}: {plural(basis.recorded_plays, "recorded play")}
                  {basis.imported_plays > 0 && ` and ${plural(basis.imported_plays, "imported one")}`}
                </span>
              )}
            </DropdownMenuLabel>
            {data.experiences.length === 0 && <p className="px-2 py-1.5 text-sm text-muted-foreground">Too little was played in these days to make one.</p>}
            {data.experiences.map((e) => (
              <DropdownMenuItem key={e.key} onSelect={() => make.mutate(e.config)} className="items-start">
                <ListMusic className="mt-0.5" aria-hidden /> <span className="min-w-0 whitespace-normal">{e.label}</span>
              </DropdownMenuItem>
            ))}
            {timeline && (
              <>
                <DropdownMenuSeparator />
                <DropdownMenuItem asChild>
                  <Link href={timeline}>
                    <CalendarRange aria-hidden /> See these days on the timeline
                  </Link>
                </DropdownMenuItem>
              </>
            )}
          </>
        ) : (
          <p className="px-2 py-1.5 text-sm text-pretty text-muted-foreground" role="status">
            {links.isError ? errorMessage(links.error, "Couldn’t ask Time Machine.") : !data ? "Looking…" : data.reason === "server_off" ? "Time Machine is turned off on this server." : "Time Machine is turned off for you. You can turn it on in its settings."}
          </p>
        )}
        {data?.reason === "off" && timeMachinePageBuilt("settings") && (
          <DropdownMenuItem asChild>
            <Link href="/time-machine/settings">Open Time Machine’s settings</Link>
          </DropdownMenuItem>
        )}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
