"use client";

/**
 * Sonara Insights (Phase 43, 58.41), W5: `/shared#<token>`, read by people without an account. It shows what the server sends
 * for the link and nothing else: no way into the app, no session, nothing about whoever shares it that they didn't choose.
 * A link that opens nothing says only that; which of the reasons it was isn't known here either.
 */
import { useMutation, useQuery } from "@tanstack/react-query";
import { Download } from "lucide-react";
import { useEffect, useId, useRef, useState, type ReactNode } from "react";
import { SonaraLogo } from "@/components/layout/logo";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { busyDelay } from "@/lib/insights/w5/busy";
import { linkTrouble, type LinkTrouble, publicLink, retryLink, useOpenedLink } from "@/lib/insights/w5/public-link";
import { saveBlob } from "@/lib/insights/w5/save-file";
import type { SharedLinkPage } from "@/lib/insights/w5/types";
import { fileName } from "@/lib/insights/w5/words";
import { formatDay } from "@/lib/stats/stats";
import { useObjectUrl } from "../sharing/card-picture";
import { LinkPageBody, linkPageAbout, linkPageTitle, saysDay } from "../sharing/link-page";

/** Asked once: what somebody reads doesn't change under them, and an open page doesn't count as another visit. */
const ONCE = { retry: retryLink, retryDelay: busyDelay, staleTime: Infinity, refetchOnWindowFocus: false, refetchOnReconnect: false } as const;

/** On paper the page is dark on white, whatever the screen shows. */
function useLightOnPaper() {
  useEffect(() => {
    const root = document.documentElement;
    let before: { dark: boolean; theme: string | null; scheme: string } | null = null;
    const start = () => {
      before ??= { dark: root.classList.contains("dark"), theme: root.getAttribute("data-theme"), scheme: root.style.colorScheme };
      root.classList.remove("dark");
      root.setAttribute("data-theme", "light");
      root.style.colorScheme = "light";
    };
    const end = () => {
      if (!before) return;
      root.classList.toggle("dark", before.dark);
      if (before.theme) root.setAttribute("data-theme", before.theme);
      root.style.colorScheme = before.scheme;
      before = null;
    };
    // Both, since not every browser sends the events.
    const paper = window.matchMedia("print");
    const turned = () => (paper.matches ? start() : end());
    turned();
    paper.addEventListener("change", turned);
    window.addEventListener("beforeprint", start);
    window.addEventListener("afterprint", end);
    return () => {
      end();
      paper.removeEventListener("change", turned);
      window.removeEventListener("beforeprint", start);
      window.removeEventListener("afterprint", end);
    };
  }, []);
}

function Frame({ children }: { children: ReactNode }) {
  return (
    <main className="mx-auto grid w-full max-w-4xl content-start gap-8 px-4 py-6 sm:px-6 sm:py-10 print:max-w-none print:p-0" data-testid="shared-link">
      <SonaraLogo markClassName="size-6" />
      {children}
    </main>
  );
}

const SAID: Record<LinkTrouble, { title: string; text: string; again: boolean }> = {
  ended: { title: "This link doesn’t work", text: "It may have ended, or it isn’t complete. Ask whoever gave it to you.", again: false },
  often: { title: "Too many tries", text: "Links were opened very often from here just now. Wait a minute, then try again.", again: true },
  busy: { title: "This takes a moment", text: "The server is still counting. Try again in a minute.", again: true },
  closed: { title: "The server isn’t available now", text: "It’s being looked after. Try again later.", again: true },
  offline: { title: "No connection to the server", text: "Check your connection, then try again.", again: true },
  failed: { title: "This couldn’t be opened", text: "Something went wrong on the server. Try again later.", again: true },
};

function Message({ title, text, onRetry, busy, testId }: { title: string; text: string; onRetry?: () => void; busy?: boolean; testId: string }) {
  return (
    <div className="grid justify-items-start gap-3" role="status" data-testid={testId}>
      <h1 className="text-xl font-semibold tracking-tight sm:text-2xl">{title}</h1>
      <p className="max-w-prose text-pretty text-muted-foreground">{text}</p>
      {onRetry && (
        <Button variant="outline" onClick={onRetry} aria-disabled={busy || undefined}>
          {busy ? "Trying again…" : "Try again"}
        </Button>
      )}
    </div>
  );
}

function Loading({ again }: { again: boolean }) {
  return (
    <div className="grid gap-4" role="status">
      <p className="text-sm text-muted-foreground">{again ? "Still counting. This can take a minute…" : "Opening what was shared…"}</p>
      <Skeleton className="h-8 w-56" aria-hidden />
      <Skeleton className="h-72 rounded-2xl" aria-hidden />
    </div>
  );
}

function CardDownload({ page, picture }: { page: SharedLinkPage; picture: Blob | undefined }) {
  const save = useMutation({
    mutationFn: async (image: "png" | "svg") => saveBlob(image === "png" && picture ? picture : await publicLink.card(image), fileName(`${linkPageTitle(page)} ${page.card?.content?.period ?? ""}`, image)),
    onError: () => {},
  });
  return (
    <div className="flex flex-wrap items-center gap-2 print:hidden">
      <Button variant="outline" onClick={() => save.mutate("png")} disabled={save.isPending} data-testid="shared-link-png">
        <Download aria-hidden /> Save the picture
      </Button>
      <Button variant="ghost" onClick={() => save.mutate("svg")} disabled={save.isPending}>
        As SVG
      </Button>
      {save.isError && (
        <p role="alert" className="text-sm text-destructive">
          {SAID[linkTrouble(save.error)].title}.
        </p>
      )}
    </div>
  );
}

function Page({ page, visit, focus }: { page: SharedLinkPage; visit: number; /** It took the place of a button, so reading starts here. */ focus: boolean }) {
  const id = useId();
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    if (focus) heading.current?.focus();
  }, [focus]);
  const hasCard = Boolean(page.card?.content);
  const picture = useQuery({ queryKey: ["insights-link", visit, "picture"], queryFn: ({ signal }) => publicLink.card("png", signal), enabled: hasCard, ...ONCE });
  const src = useObjectUrl(picture.data);
  const about = linkPageAbout(page);
  return (
    <article className="grid min-w-0 gap-6" aria-labelledby={id}>
      <header className="grid gap-1">
        <h1 id={id} ref={heading} tabIndex={-1} className="text-2xl font-semibold tracking-tight break-words outline-none sm:text-3xl" dir="auto">
          {linkPageTitle(page)}
        </h1>
        {about && (
          <p className="text-pretty break-words text-muted-foreground" dir="auto">
            {about}
          </p>
        )}
        {page.through && !saysDay(about, page.through) && <p className="text-sm text-muted-foreground">Counted up to {formatDay(page.through)}.</p>}
      </header>
      <LinkPageBody page={page} picture={src} problem={picture.isError ? "The picture can’t be drawn now. Everything on it is below, as text." : undefined} />
      {hasCard && <CardDownload page={page} picture={picture.data} />}
      <footer className="border-t pt-4 text-sm text-pretty text-muted-foreground">Listening statistics from a Sonara server. Whoever shares them can end this link at any time.</footer>
    </article>
  );
}

function Opened({ visit }: { visit: number }) {
  const [tried, setTried] = useState(false);
  const query = useQuery({ queryKey: ["insights-link", visit], queryFn: ({ signal }) => publicLink.page(signal), ...ONCE });
  if (query.isPending) return <Loading again={query.failureCount > 0} />;
  if (query.isError) {
    const trouble = linkTrouble(query.error);
    const { title, text, again } = SAID[trouble];
    const retry = () => {
      if (query.isFetching) return;
      setTried(true);
      void query.refetch();
    };
    return <Message title={title} text={text} onRetry={again ? retry : undefined} busy={query.isFetching} testId={`shared-link-${trouble}`} />;
  }
  return <Page page={query.data} visit={visit} focus={tried} />;
}

export function SharedLinkView() {
  const link = useOpenedLink();
  useLightOnPaper();
  return (
    <Frame>
      {!link ? (
        <Loading again={false} />
      ) : link.visit === 0 ? (
        <Message title="Open the link again" text="This page shows what a link leads to, and the link isn’t kept here. After loading the page again, open the link you were given once more." testId="shared-link-none" />
      ) : (
        <Opened key={link.visit} visit={link.visit} />
      )}
    </Frame>
  );
}
