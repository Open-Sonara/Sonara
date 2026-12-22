"use client";

/**
 * Sonara Visualizer (Phase 44), editor: `/visualizer/edit/[ref]` and `/visualizer/edit/new[?from=ref]`. Loads the preset
 * (or the one a new preset starts from), brings back a draft this browser kept, and opens the editor. The access checks
 * (signed in, `visualizer.use`, the Visualizer on) are the center's frame's; the server checks every save again.
 */
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { EmptyState, ErrorState, ListSkeleton, LoadingRegion } from "@/components/ui/states";
import { isApiError } from "@/lib/api/errors";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { normalize } from "@/lib/visualizer/scene/normalize";
import type { PresetDocument } from "@/lib/visualizer/scene/types";
import { blankPreset } from "@/lib/viz-app/editor/blank";
import { readDraft } from "@/lib/viz-app/editor/draft";
import { NEW_PRESET } from "@/lib/viz-app/editor/links";
import { readPresetRef, VIZ_HOME } from "@/lib/viz-app/nav";
import type { PresetRef, VizPresetDetail } from "@/lib/viz-app/types";
import { usePreset, useVizCapabilities, useVizSettings } from "@/lib/viz-app/use-visualizer";
import { Editor, type DraftFound } from "./editor";
import { same, type EditorStart } from "./use-editor";

/** A new preset that starts as another one: the person's own, saying what it is based on. */
export function startFrom(source: VizPresetDetail): PresetDocument {
  const doc = source.document;
  return {
    ...doc,
    meta: { ...doc.meta, name: `${doc.meta.name} (copy)`.slice(0, 100), author: "", based_on: { name: doc.meta.name, author: doc.meta.author } },
  };
}

/** A draft from this browser, checked like any document: it is data somebody's browser kept. */
function draftOf(user: string, key: string): { doc: PresetDocument; at: number; version: number } | null {
  const draft = readDraft(user, key);
  const doc = draft ? normalize(draft.doc).doc : null;
  return draft && doc ? { doc, at: draft.at, version: draft.version } : null;
}

function Ready({ presetRef, detail, source, user }: { presetRef: PresetRef | null; detail: VizPresetDetail | null; source: VizPresetDetail | null; user: string }) {
  const settings = useVizSettings();
  const capabilities = useVizCapabilities();
  const [{ start, draft }] = useState((): { start: EditorStart; draft: DraftFound | null } => {
    const saved = detail?.document ?? null;
    const base = saved ?? (source ? startFrom(source) : blankPreset());
    const key = presetRef ?? (source ? `new:${source.ref}` : NEW_PRESET);
    const version = detail?.version ?? 0;
    const found = draftOf(user, key);
    if (found && !same(found.doc, base)) {
      // Made from what is saved now: it comes back by itself. From an older version: offered.
      const fits = !detail || found.version === detail.version;
      return { start: { key, doc: fits ? found.doc : base, saved, version, base }, draft: { doc: found.doc, instead: base, at: found.at, older: !fits } };
    }
    return { start: { key, doc: base, saved, version, base }, draft: null };
  });
  return (
    <Editor
      start={start}
      user={user}
      presetRef={presetRef}
      detail={detail}
      origin={source ? { origin: source.origin, source_format: source.source_format, mine: source.mine } : null}
      settings={settings.data?.settings ?? null}
      categories={capabilities.data?.categories}
      draft={draft}
    />
  );
}

function Missing() {
  return (
    <EmptyState
      title="There is no such preset"
      description="It may have been deleted, or it isn't shared with you."
      action={
        <Button asChild variant="outline">
          <Link href={VIZ_HOME}>All presets</Link>
        </Button>
      }
    />
  );
}

export function EditorPage({ refParam }: { refParam: string }) {
  const user = useCurrentUser();
  const search = useSearchParams();
  const isNew = refParam === NEW_PRESET;
  const presetRef = isNew ? null : readPresetRef(refParam);
  const from = isNew ? readPresetRef(search.get("from")) : null;
  const preset = usePreset(presetRef);
  const source = usePreset(from);

  if (!isNew && !presetRef) return <Missing />;
  const query = isNew ? (from ? source : null) : preset;
  if (query?.isPending)
    return (
      <LoadingRegion label="Loading the preset">
        <ListSkeleton rows={6} />
      </LoadingRegion>
    );
  if (query?.isError) {
    if (isApiError(query.error) && (query.error.status === 404 || query.error.status === 403)) return <Missing />;
    return <ErrorState error={query.error} title="Couldn’t load the preset" onRetry={() => void query.refetch()} />;
  }
  return <Ready key={presetRef ?? `new:${from ?? ""}`} presetRef={presetRef} detail={isNew ? null : (preset.data ?? null)} source={isNew ? (source.data ?? null) : (preset.data ?? null)} user={user.id} />;
}
