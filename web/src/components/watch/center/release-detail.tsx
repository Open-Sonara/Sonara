"use client";

/**
 * Sonara Watch (Phase 37), WX: the release detail page (`/watch/releases/[id]`, §53.34) for any release group, in the
 * library or not, over WR's `GET /watch/releases/{id}`: lifecycle, the expected date with its precision and
 * confidence, sources, date history, track availability, completeness (the release panel's part), acquisition,
 * Quality compliance, replication, release history and actions. A section whose part isn't built on this server is
 * labelled as not available, never filled in; the server leaves out what content restrictions hide (404).
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, CloudOff, Disc3, Heart, Inbox, X } from "lucide-react";
import Link from "next/link";
import type { ReactNode } from "react";
import { toast } from "sonner";
import { Artwork } from "@/components/player/artwork";
import { Button } from "@/components/ui/button";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import { ReleaseWatchPanel } from "@/components/watch/release/release-watch-panel";
import { errorMessage, isApiError } from "@/lib/api/errors";
import type { UUID } from "@/lib/api/types";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { releaseDateText, releaseTypeSingular } from "@/lib/collections/monitoring";
import { watchKeys } from "@/lib/watch/api";
import { centerApi, centerKeys, CHANGE_TYPE_LABELS, changeDetailText, releaseActionsApi, type ReleaseDetailView, TRACK_STATE_LABELS } from "@/lib/watch/center";
import { CONFIDENCE_LABELS, type DatePrecision } from "@/lib/watch/types";
import { formatDateTime, formatRelativeTime } from "@/lib/utils/format";
import { LifecycleBadge, releaseWhen } from "./shared";

const PRECISION_WORDS: Record<DatePrecision, string> = { day: "Exact day", month: "Month only", year: "Year only", window: "A window of dates", unknown: "Date not known" };

function dateWithPrecision(value: string | null, precision: string | null | undefined): string {
  const p = precision === "day" || precision === "month" || precision === "year" ? precision : null;
  return releaseDateText(value, p);
}

function Section({ title, children, testId }: { title: string; children: ReactNode; testId?: string }) {
  return (
    <section aria-label={title} className="grid min-w-0 gap-2" data-testid={testId}>
      <h3 className="text-base font-semibold">{title}</h3>
      {children}
    </section>
  );
}

/** A section another part provides: null means that part isn't on this server, said plainly. */
function NotOnServer({ what }: { what: string }) {
  return <p className="text-sm text-muted-foreground">{what} isn’t available on this server.</p>;
}

function words(key: string): string {
  const text = key.replace(/_/g, " ");
  return text.charAt(0).toUpperCase() + text.slice(1);
}

/** Plain values of a section another part fills (counts, states), labelled by their keys. */
function Facts({ data, testId }: { data: Record<string, unknown>; testId?: string }) {
  const rows = Object.entries(data).filter(([, v]) => typeof v === "number" || typeof v === "string" || typeof v === "boolean");
  if (rows.length === 0) return <p className="text-sm text-muted-foreground">Nothing to show yet.</p>;
  return (
    <dl className="grid gap-x-4 gap-y-1 text-sm sm:grid-cols-[max-content_1fr]" data-testid={testId}>
      {rows.map(([k, v]) => (
        <div key={k} className="contents">
          <dt className="text-muted-foreground">{words(k)}</dt>
          <dd className="font-medium tabular-nums">{typeof v === "boolean" ? (v ? "Yes" : "No") : typeof v === "number" ? v.toLocaleString("en-US") : words(String(v))}</dd>
        </div>
      ))}
    </dl>
  );
}

function Header({ data }: { data: ReleaseDetailView }) {
  const s = data.summary;
  const type = [releaseTypeSingular(s.primary_type), ...s.secondary_types.map(words)].join(" · ");
  return (
    <header className="flex min-w-0 flex-wrap items-end gap-4" data-testid="watch-release-header">
      {s.artwork_url ? (
        <Artwork src={s.artwork_url} size={256} className="size-32 shrink-0" rounded="rounded-xl" sizes="128px" alt="" />
      ) : (
        <div className="grid size-32 shrink-0 place-items-center rounded-xl bg-muted text-muted-foreground" aria-hidden>
          <Disc3 className="size-10" />
        </div>
      )}
      <div className="grid min-w-0 flex-1 gap-1.5">
        <p className="text-sm text-muted-foreground">{type}</p>
        <h2 className="text-2xl font-semibold tracking-tight text-balance">{s.title}</h2>
        {s.artist_name &&
          (s.artist_id ? (
            <Link href={`/artists/${s.artist_id}`} className="justify-self-start font-medium underline-offset-4 hover:underline">
              {s.artist_name}
            </Link>
          ) : (
            <p className="font-medium">{s.artist_name}</p>
          ))}
        <div className="flex flex-wrap items-center gap-2 text-sm">
          <LifecycleBadge lifecycle={s.lifecycle} />
          <span data-testid="watch-release-date">{releaseWhen(s)}</span>
          <span className="text-muted-foreground">({PRECISION_WORDS[s.date_precision] ?? s.date_precision}{s.release_timezone ? `, ${s.release_timezone}` : ""})</span>
          {s.owned && s.album_id && (
            <Link href={`/albums/${s.album_id}`}>
              <ToneBadge tone="good">In your library</ToneBadge>
            </Link>
          )}
          {s.owned === false && <ToneBadge tone="neutral">Not in your library</ToneBadge>}
          {s.followed && <ToneBadge tone="neutral">Artist followed</ToneBadge>}
          {s.monitored && <ToneBadge tone="neutral">Monitored</ToneBadge>}
        </div>
        <p className="text-xs text-muted-foreground">{s.checked_at ? `Checked in the catalog ${formatRelativeTime(s.checked_at)}` : "Not checked in a catalog yet"}</p>
      </div>
    </header>
  );
}

function Actions({ data }: { data: ReleaseDetailView }) {
  const user = useCurrentUser();
  const queryClient = useQueryClient();
  const id = data.summary.release_group_id;
  const act = useMutation({
    mutationFn: (action: "approve" | "dismiss") => releaseActionsApi[action](id),
    onSuccess: (_, action) => {
      void queryClient.invalidateQueries({ queryKey: watchKeys.discoveries });
      void queryClient.invalidateQueries({ queryKey: centerKeys.release(id) });
      toast.success(action === "approve" ? "Approved in your Discovery Inbox." : "Dismissed from your Discovery Inbox.");
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t do that.")),
  });
  const canMonitor = hasPermission(user, "collections.use");
  if (!canMonitor) return null;
  return (
    <div className="flex flex-wrap gap-2" data-testid="watch-release-actions">
      <Button variant="outline" onClick={() => act.mutate("approve")} disabled={act.isPending}>
        <Check aria-hidden /> Approve download
      </Button>
      <Button variant="outline" onClick={() => act.mutate("dismiss")} disabled={act.isPending}>
        <X aria-hidden /> Dismiss from Discovery Inbox
      </Button>
      <Button asChild variant="ghost">
        <Link href="/watch/inbox">
          <Inbox aria-hidden /> Discovery Inbox
        </Link>
      </Button>
    </div>
  );
}

function Tracks({ data }: { data: ReleaseDetailView }) {
  const wish = useMutation({
    mutationFn: (title: string) => releaseActionsApi.wishlist({ title, artists: data.summary.artist_name ? [data.summary.artist_name] : [], album: data.summary.title }),
    onSuccess: (_, title) => toast.success(`${title} is on your wishlist.`),
    onError: (e) => toast.error(errorMessage(e, "Couldn’t add it to your wishlist.")),
  });
  if (data.tracks.length === 0) return <p className="text-sm text-muted-foreground">No track list in the catalog yet.</p>;
  const discs = new Set(data.tracks.map((t) => t.disc)).size;
  return (
    <ol className="divide-y rounded-2xl border bg-card" data-testid="watch-release-tracks">
      {data.tracks.map((t) => (
        <li key={`${t.disc}-${t.position}`} className="flex min-w-0 flex-wrap items-center gap-3 px-4 py-2 text-sm" data-state={t.state}>
          <span className="w-10 shrink-0 text-muted-foreground tabular-nums">{discs > 1 ? `${t.disc}.${t.position}` : t.position}</span>
          <span className="min-w-0 flex-1 truncate">
            {t.owned_track_id ? (
              <Link href={`/tracks/${t.owned_track_id}`} className="underline-offset-4 hover:underline">
                {t.title}
              </Link>
            ) : (
              t.title
            )}
          </span>
          <ToneBadge tone={t.state === "owned" ? "good" : t.state === "missing" ? "warning" : "neutral"}>{TRACK_STATE_LABELS[t.state] ?? words(t.state)}</ToneBadge>
          {t.available_since && <span className="text-xs text-muted-foreground">Out since {releaseDateText(t.available_since)}</span>}
          {(t.state === "missing" || t.state === "released") && (
            <Button variant="ghost" size="sm" aria-label={`Add ${t.title} to your wishlist`} onClick={() => wish.mutate(t.title)} disabled={wish.isPending}>
              <Heart aria-hidden /> Wishlist
            </Button>
          )}
        </li>
      ))}
    </ol>
  );
}

function Body({ data }: { data: ReleaseDetailView }) {
  const s = data.summary;
  const noCatalog = data.sources.length === 0;
  return (
    <div className="grid min-w-0 gap-6" data-testid="watch-release">
      <Header data={data} />
      {noCatalog && (
        <p role="status" className="flex items-center gap-2 rounded-xl border px-3 py-2 text-sm text-muted-foreground" data-testid="watch-release-local">
          <CloudOff className="size-4 shrink-0" aria-hidden /> No catalog source lists this release here: what you see comes from your library and stored catalog data.
        </p>
      )}
      <Actions data={data} />
      <ReleaseWatchPanel releaseGroupId={s.release_group_id} albumId={s.album_id} title={s.title} surface="release" />
      <Section title="Tracks" testId="watch-release-tracks-section">
        <Tracks data={data} />
      </Section>
      <div className="grid min-w-0 gap-6 lg:grid-cols-2">
        <Section title="Acquisition" testId="watch-release-acquisition">
          {data.acquisition ? <Facts data={data.acquisition} /> : <NotOnServer what="Acquisition status for this release" />}
        </Section>
        <Section title="Sound quality" testId="watch-release-quality">
          {data.quality ? <Facts data={data.quality} /> : <NotOnServer what="Sonara Quality’s compliance for this release" />}
        </Section>
        <Section title="Replication" testId="watch-release-storage">
          {data.storage ? <Facts data={data.storage} /> : <NotOnServer what="Replication status for this release" />}
        </Section>
        <Section title="Availability by region" testId="watch-release-regions">
          {data.regions === null || data.regions === undefined ? (
            <NotOnServer what="Regional availability" />
          ) : data.regions.length === 0 ? (
            <p className="text-sm text-muted-foreground">No source states where this release is available.</p>
          ) : (
            <ul className="grid gap-1 text-sm">
              {data.regions.map((r) => (
                <li key={r.region} className="flex flex-wrap gap-2">
                  <span className="font-medium">{r.region}</span>
                  <span>{words(r.state)}</span>
                  {r.available_from && <span className="text-muted-foreground">from {releaseDateText(r.available_from)}</span>}
                </li>
              ))}
            </ul>
          )}
        </Section>
      </div>
      <Section title="Editions" testId="watch-release-editions">
        {data.editions.length === 0 ? (
          <p className="text-sm text-muted-foreground">No editions in the catalog yet.</p>
        ) : (
          <ul className="divide-y rounded-2xl border bg-card text-sm">
            {data.editions.map((e) => (
              <li key={e.id} className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1 px-4 py-2">
                {e.album_id ? (
                  <Link href={`/albums/${e.album_id}`} className="font-medium underline-offset-4 hover:underline">
                    {e.title}
                  </Link>
                ) : (
                  <span className="font-medium">{e.title}</span>
                )}
                <span className="text-muted-foreground">
                  {[e.format, e.country, dateWithPrecision(e.date, e.date_precision), e.label, e.catalog_number, e.track_count ? `${e.track_count} tracks` : null, e.status && e.status !== "official" ? words(e.status) : null]
                    .filter(Boolean)
                    .join(" · ")}
                </span>
                {e.album_id && <ToneBadge tone="good">In your library</ToneBadge>}
              </li>
            ))}
          </ul>
        )}
      </Section>
      <div className="grid min-w-0 gap-6 lg:grid-cols-2">
        <Section title="Date history" testId="watch-release-dates">
          {data.date_history.length === 0 ? (
            <p className="text-sm text-muted-foreground">The date hasn’t changed since Sonara first saw it.</p>
          ) : (
            <ol className="grid gap-1.5 text-sm">
              {data.date_history.map((d, i) => (
                <li key={`${d.observed_at}-${i}`} className="grid gap-0.5">
                  <span>
                    {dateWithPrecision(d.old_value, d.old_precision)} → <span className="font-medium">{dateWithPrecision(d.new_value, d.new_precision)}</span>
                  </span>
                  <span className="text-xs text-muted-foreground">
                    {[formatDateTime(d.observed_at), d.provider, d.confidence ? CONFIDENCE_LABELS[d.confidence] : null].filter(Boolean).join(" · ")}
                  </span>
                </li>
              ))}
            </ol>
          )}
        </Section>
        <Section title="Sources" testId="watch-release-sources">
          {data.sources.length === 0 ? (
            <p className="text-sm text-muted-foreground">No catalog source yet.</p>
          ) : (
            <ul className="grid gap-1 text-sm">
              {data.sources.map((src) => (
                <li key={`${src.provider}-${src.external_id}`} className="flex flex-wrap gap-2">
                  <span className="font-medium">{words(src.provider)}</span>
                  <span className="text-muted-foreground">{src.checked_at ? `checked ${formatRelativeTime(src.checked_at)}` : "not checked yet"}</span>
                </li>
              ))}
            </ul>
          )}
        </Section>
      </div>
      <Section title="Release history" testId="watch-release-history">
        {data.changes.length === 0 ? (
          <p className="text-sm text-muted-foreground">No changes recorded for this release.</p>
        ) : (
          <ol className="divide-y rounded-2xl border bg-card text-sm">
            {data.changes.map((c) => {
              const detail = changeDetailText({ details: { field: c.field, old_value: c.old_value, new_value: c.new_value } });
              return (
                <li key={c.id} className="grid gap-0.5 px-4 py-2">
                  <div className="flex flex-wrap justify-between gap-2">
                    <span className="font-medium">{c.change_type === "addition" && c.is_new_release ? "New release" : (CHANGE_TYPE_LABELS[c.change_type] ?? words(c.change_type))}</span>
                    <time dateTime={c.observed_at} className="text-xs text-muted-foreground">
                      {formatDateTime(c.observed_at)}
                    </time>
                  </div>
                  {detail && <span className="text-muted-foreground">{detail}</span>}
                </li>
              );
            })}
          </ol>
        )}
      </Section>
    </div>
  );
}

/** `/watch/releases/[id]`. */
export function ReleaseDetail({ id }: { id: UUID }) {
  const query = useQuery({ queryKey: centerKeys.release(id), queryFn: () => centerApi.release(id), retry: (n, e) => !(isApiError(e) && (e.status < 500 || e.code === "not_supported")) && n < 2 });
  if (query.isPending) return <ListSkeleton rows={5} />;
  if (query.isError) {
    const e = query.error;
    if (isApiError(e) && e.code === "not_supported") {
      return (
        <EmptyState
          icon={Disc3}
          title="Release pages aren’t available on this server yet"
          description="They need the release catalog part of Sonara Watch (Phase 37). Your albums keep their own pages in the library."
          className="mt-2"
        />
      );
    }
    if (isApiError(e) && e.status === 404) return <EmptyState icon={Disc3} title="Release not found" description="It may have been removed from the catalog, or it isn’t available to your account." className="mt-2" />;
    return <ErrorState error={e} title="Couldn’t load this release" onRetry={() => void query.refetch()} />;
  }
  return <Body data={query.data} />;
}
