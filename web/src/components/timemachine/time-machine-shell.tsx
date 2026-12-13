"use client";

/**
 * Sonara Time Machine (Phase 41): the frame of the Time Machine center's pages: title, grouped section links (a vertical
 * list on larger screens, scrolling chips on phones) and the center's permission check (`library.stream`). Demo guests
 * may use Time Machine (their data goes with the guest), so there's no demo notice. Sections come from
 * `lib/timemachine/nav.ts` and appear only once their page works and the person may open it. Pages show
 * `TimeMachineOff` when the server answers `409 timemachine_disabled` (off for the server, or turned off by the person,
 * who can turn it on again here).
 */
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Hourglass, PowerOff } from "lucide-react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import type { ReactNode } from "react";
import { toast } from "sonner";
import { PageHeader } from "@/components/layout/page-header";
import { Button } from "@/components/ui/button";
import { EmptyState } from "@/components/ui/states";
import { errorMessage } from "@/lib/api/errors";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { type DisabledReason, timeMachineApi, timeMachineKeys } from "@/lib/timemachine/api";
import { activeTimeMachineSection, canUseTimeMachine, groupedTimeMachineSections, type TimeMachineSection, visibleTimeMachineSections } from "@/lib/timemachine/nav";
import { cn } from "@/lib/utils";

function SectionLink({ section, active }: { section: TimeMachineSection; active: boolean }) {
  return (
    <Link
      href={section.href}
      aria-current={active ? "page" : undefined}
      className={cn(
        "flex h-9 shrink-0 items-center rounded-lg px-3 text-sm font-medium whitespace-nowrap outline-none transition-colors focus-visible:ring-2 focus-visible:ring-ring",
        active ? "bg-accent text-foreground" : "text-muted-foreground hover:bg-accent/60 hover:text-foreground",
      )}
    >
      {section.label}
    </Link>
  );
}

export function TimeMachineNav() {
  const pathname = usePathname();
  const user = useCurrentUser();
  const sections = visibleTimeMachineSections(user);
  const active = activeTimeMachineSection(pathname, sections);
  if (sections.length === 0) return null;
  const groups = groupedTimeMachineSections(sections);
  return (
    <nav aria-label="Time Machine" className="min-w-0">
      {/* Phones: horizontally scrolling chips */}
      <ul className="scrollbar-thin -mx-4 flex gap-1 overflow-x-auto px-4 pb-2 md:hidden">
        {sections.map((s) => (
          <li key={s.href}>
            <SectionLink section={s} active={s.href === active} />
          </li>
        ))}
      </ul>
      {/* Larger screens: grouped vertical list */}
      <div className="hidden gap-5 md:grid">
        {groups.map((g) => (
          <div key={g.group} className="grid gap-1">
            <p className="px-3 text-[0.7rem] font-semibold uppercase tracking-[0.08em] text-muted-foreground">{g.label}</p>
            <ul className="grid gap-0.5">
              {g.sections.map((s) => (
                <li key={s.href}>
                  <SectionLink section={s} active={s.href === active} />
                </li>
              ))}
            </ul>
          </div>
        ))}
      </div>
    </nav>
  );
}

/** Shown instead of a Time Machine page while it's off: for the server (an administrator turns it on), or for the
 * person (a button turns it on again; their data was kept). */
export function TimeMachineOff({ reason }: { reason: DisabledReason }) {
  const queryClient = useQueryClient();
  const turnOn = useMutation({
    mutationFn: () => timeMachineApi.savePreferences({ enabled: true }),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: timeMachineKeys.all });
      void queryClient.invalidateQueries({ queryKey: ["me", "library"] });
      toast.success("Time Machine is on");
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t turn Time Machine on.")),
  });
  if (reason === "server") {
    return (
      <EmptyState
        icon={PowerOff}
        title="Time Machine is turned off on this server"
        description="An administrator can turn it on again in the server settings. Nothing was deleted."
        className="mt-2"
      />
    );
  }
  return (
    <EmptyState
      icon={PowerOff}
      title="You turned Time Machine off"
      description="Your listening history and anything you made in Time Machine were kept. Turn it on to use it again."
      action={
        <Button onClick={() => turnOn.mutate()} disabled={turnOn.isPending} data-testid="timemachine-turn-on">
          {turnOn.isPending ? "Turning on…" : "Turn Time Machine on"}
        </Button>
      }
      className="mt-2"
    />
  );
}

/** Shown instead of the center to people without `library.stream`. */
export function TimeMachineAccessNeeded() {
  return (
    <EmptyState
      icon={Hourglass}
      title="Time Machine isn’t available for your account"
      description="Time Machine needs the library.stream permission. Ask an administrator to add it to your role."
      className="mt-6"
    />
  );
}

export function TimeMachineShell({ children }: { children: ReactNode }) {
  const user = useCurrentUser();
  if (!canUseTimeMachine(user)) return <TimeMachineAccessNeeded />;
  return (
    <div className="grid min-w-0 gap-4 pt-4 md:pt-6" data-testid="timemachine-shell">
      <PageHeader
        title="Time Machine"
        description="Your listening through the years: what you played, when, and how much of it Sonara knows."
        className="pb-0"
      />
      <div className="grid min-w-0 grid-cols-1 gap-6 md:grid-cols-[13rem_minmax(0,1fr)] md:gap-10">
        <TimeMachineNav />
        <div className="grid min-w-0 content-start gap-6">{children}</div>
      </div>
    </div>
  );
}
