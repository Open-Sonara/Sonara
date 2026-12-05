"use client";

/**
 * Sonara Quality (Phase 36), QA: Suspected Transcodes (`/quality/suspected-transcodes`): files whose verdict (a
 * person's counts) is possible or likely lossy origin, with the confidence and every signal, so people can judge for
 * themselves; `?kind=resolution` lists upsampled or padded files instead. Managers record their own verdict.
 */
import { useInfiniteQuery } from "@tanstack/react-query";
import { FileSearch } from "lucide-react";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useState } from "react";
import { LoadMore } from "@/components/library/cards";
import { PageIntro } from "@/components/settings/settings-section";
import { Button } from "@/components/ui/button";
import { EmptyState, ErrorState, ListSkeleton } from "@/components/ui/states";
import { ToneBadge } from "@/components/ui/tone-badge";
import {
  analysisApi,
  analysisKeys,
  authenticityExplanation,
  formatBitDepth,
  formatHz,
  labelOf,
  SIGNAL_LABELS,
  type SuspectedItem,
  type SuspectedKind,
} from "@/lib/quality/analysis";
import { formatDateTime, formatRelativeTime } from "@/lib/utils/format";
import { cn } from "@/lib/utils";
import { AuthenticityBadge, FileTitle, useCanManageQuality, VerdictDialog } from "./common";

const KINDS: { value: SuspectedKind; label: string }[] = [
  { value: "lossy_origin", label: "Lossy origin" },
  { value: "resolution", label: "Upsampled or padded" },
];

export function SuspectedPage() {
  const params = useSearchParams();
  const router = useRouter();
  const pathname = usePathname();
  const kind: SuspectedKind = params.get("kind") === "resolution" ? "resolution" : "lossy_origin";
  const canManage = useCanManageQuality();
  const [deciding, setDeciding] = useState<SuspectedItem | null>(null);
  const list = useInfiniteQuery({
    queryKey: analysisKeys.suspected(kind),
    queryFn: ({ pageParam }) => analysisApi.suspected({ kind, cursor: pageParam }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor ?? undefined,
  });
  const rows = list.data?.pages.flatMap((p) => p.items) ?? [];
  const choose = (value: SuspectedKind) => router.replace(value === "lossy_origin" ? pathname : `${pathname}?kind=${value}`, { scroll: false });

  return (
    <div className="grid min-w-0 gap-4" data-testid="suspected-transcodes">
      <PageIntro
        title="Suspected transcodes"
        description="Lossless files that may have been made from lossy audio, judged from the spectrum, encoder tags and where they came from. These are estimates, not proof: mastering filters and older recordings can look the same. Nothing here is deleted, downgraded or replaced automatically."
      />
      <div role="group" aria-label="Show" className="flex flex-wrap gap-1">
        {KINDS.map((k) => (
          <Button key={k.value} variant={k.value === kind ? "secondary" : "ghost"} size="sm" aria-pressed={k.value === kind} onClick={() => choose(k.value)}>
            {k.label}
          </Button>
        ))}
      </div>
      {kind === "resolution" && (
        <p className="text-sm text-muted-foreground">Files whose sample rate or bit depth is higher than their content: nothing above the original sample rate’s range (upsampled), or low bits never used (padded). They aren’t damaged, just not the resolution they claim.</p>
      )}
      {list.isPending ? (
        <ListSkeleton rows={4} />
      ) : list.isError ? (
        <ErrorState error={list.error} title="Couldn’t load the list" onRetry={() => void list.refetch()} />
      ) : rows.length === 0 ? (
        <EmptyState
          icon={FileSearch}
          title={kind === "resolution" ? "No upsampled or padded files found" : "No suspected transcodes"}
          description="Only analyzed files are judged. The Analysis queue lists the files still waiting."
        />
      ) : (
        <>
          <ul className="grid gap-2" aria-label="Suspected files" data-testid="suspected-list">
            {rows.map((item) => (
              <SuspectedRow key={item.audio_file_id} item={item} kind={kind} canManage={canManage} onDecide={() => setDeciding(item)} />
            ))}
          </ul>
          <LoadMore hasMore={Boolean(list.hasNextPage)} loading={list.isFetchingNextPage} onLoad={() => void list.fetchNextPage()} />
        </>
      )}
      {deciding && <VerdictDialog audioFileId={deciding.audio_file_id} title={deciding.title ?? "this file"} current={deciding.authenticity} onClose={() => setDeciding(null)} />}
    </div>
  );
}

function SuspectedRow({ item, kind, canManage, onDecide }: { item: SuspectedItem; kind: SuspectedKind; canManage: boolean; onDecide: () => void }) {
  const signals = (item.authenticity?.signals ?? []).filter((s) => kind === "lossy_origin" || s.code === "upsampled" || s.code === "padded_bit_depth");
  return (
    <li className="grid min-w-0 gap-2 rounded-xl border bg-card p-3" data-testid="suspected-row">
      <div className="flex min-w-0 flex-wrap items-start gap-2">
        <div className="min-w-0 flex-1">
          <FileTitle file={item} />
        </div>
        <AuthenticityBadge authenticity={item.authenticity} />
        {!item.current && <ToneBadge tone="neutral">Older analysis</ToneBadge>}
      </div>
      {kind === "lossy_origin" && <p className="text-xs text-muted-foreground">{authenticityExplanation(item.authenticity)}</p>}
      <dl className="flex flex-wrap gap-x-4 gap-y-1 text-xs">
        <div className="flex gap-1">
          <dt className="text-muted-foreground">Content stops at</dt>
          <dd className="font-medium">{item.cutoff_hz ? formatHz(item.cutoff_hz) : "the top of the range"}</dd>
        </div>
        <div className="flex gap-1">
          <dt className="text-muted-foreground">Bit depth</dt>
          <dd className="font-medium">{formatBitDepth(item.bit_depth, item.effective_bit_depth)}</dd>
        </div>
        <div className="flex gap-1">
          <dt className="text-muted-foreground">Analyzed</dt>
          <dd className="font-medium" title={formatDateTime(item.analyzed_at)}>
            {formatRelativeTime(item.analyzed_at)}
          </dd>
        </div>
      </dl>
      {signals.length > 0 && (
        <ul className="grid gap-1 text-xs" aria-label="Signals">
          {signals.map((s, index) => (
            <li key={`${s.code}-${index}`} className={cn("rounded-lg bg-muted/50 px-2 py-1", s.weight === 0 && "text-muted-foreground")}>
              <span className="font-medium">{labelOf(SIGNAL_LABELS, s.code)}</span>
              {s.weight > 0 ? ` (weight ${Math.round(s.weight * 100)}%)` : " (reported, weighs nothing)"}: {s.message}
            </li>
          ))}
        </ul>
      )}
      {item.authenticity?.override && (
        <p className="text-xs text-muted-foreground">
          Verdict set by {item.authenticity.override.by_name ?? "a manager"}
          {item.authenticity.override.at ? ` ${formatRelativeTime(item.authenticity.override.at)}` : ""}
          {item.authenticity.override.note ? `: “${item.authenticity.override.note}”` : ""}
        </p>
      )}
      {canManage && (
        <div className="flex flex-wrap gap-2">
          <Button variant="outline" size="sm" onClick={onDecide} aria-label={`Set verdict for ${item.title ?? "this file"}`}>
            Set verdict
          </Button>
        </div>
      )}
    </li>
  );
}
