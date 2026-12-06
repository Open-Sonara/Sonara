"use client";

/**
 * Sonara Migration (Phase 38), MX: New migration (`/migration/new`). Without a draft it starts one (where you're coming
 * from, then connecting it); with `?plan=<id>` it continues that draft where it was left, in any session.
 */
import { useSearchParams } from "next/navigation";
import { StartMigration } from "./start";
import { WizardDraft } from "./draft";

const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export function NewMigration() {
  const params = useSearchParams();
  const plan = params.get("plan");
  if (plan && UUID_RE.test(plan)) return <WizardDraft key={plan} planId={plan} />;
  return (
    <div className="grid gap-4">
      <div className="grid gap-1">
        <h2 className="text-lg font-semibold tracking-tight">New migration</h2>
        <p className="text-sm text-muted-foreground">Bring your library, playlists, history and more from another app or server. Nothing is imported until you’ve seen a preview and approved it.</p>
      </div>
      <StartMigration />
    </div>
  );
}
