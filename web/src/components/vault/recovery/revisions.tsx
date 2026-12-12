"use client";

/**
 * Sonara Vault (Phase 40), W2: the revision history page (`/vault/revisions`). Earlier states of what people set up,
 * newest first, filtered by kind and to what you own; `?entity_type=&entity_id=` opens one item's history (the
 * History links on profiles, rules, module settings and themes, and the playlist page). Compare and restore live in
 * {@link RevisionList}. Metadata keeps its own field history in the metadata editor; Flow steps are versions,
 * restored from the workflow editor.
 */
import { X } from "lucide-react";
import Link from "next/link";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Label } from "@/components/ui/label";
import { REVISION_ENTITY_TYPES, entityHref, entityNoun, entityPlural, type RevisionEntityType } from "@/lib/vault/entities";
import { RevisionList } from "./revision-list";
import { RecoveryPage } from "./shared";

const TYPE_OPTIONS = [{ value: "any", label: "Everything" }, ...REVISION_ENTITY_TYPES.map((t) => ({ value: t as string, label: entityPlural(t) }))];

function knownType(value: string | null): RevisionEntityType | null {
  return value && (REVISION_ENTITY_TYPES as readonly string[]).includes(value) ? (value as RevisionEntityType) : null;
}

export function RevisionHistory() {
  const params = useSearchParams();
  const router = useRouter();
  const pathname = usePathname();
  const entityType = knownType(params.get("entity_type"));
  const entityId = entityType ? (params.get("entity_id")?.trim() || null) : null;
  const mine = params.get("mine") === "true";

  const update = (changes: Record<string, string | null>) => {
    const next = new URLSearchParams(params.toString());
    for (const [key, value] of Object.entries(changes)) {
      if (value) next.set(key, value);
      else next.delete(key);
    }
    const query = next.toString();
    router.replace(query ? `${pathname}?${query}` : pathname, { scroll: false });
  };

  const noun = entityType ? entityNoun(entityType) : "item";
  const href = entityType && entityId ? entityHref(entityType, entityId) : null;
  return (
    <RecoveryPage
      title="Revision history"
      permission="vault.use"
      testId="vault-revisions"
      description="Earlier states of what you set up: playlists, smart playlists, folders, workflows, profiles, rules and settings. Sonara keeps one before each change. Compare one with now and bring it back: the state it replaces is kept as a revision first, so you can undo a restore."
    >
      <div className="flex flex-wrap items-end gap-3">
        <FormField label="Kind" className="w-full sm:w-64">
          {(control) => (
            <SelectField {...control} value={entityType ?? "any"} onValueChange={(value) => update({ entity_type: value === "any" ? null : value, entity_id: null })} options={TYPE_OPTIONS} />
          )}
        </FormField>
        <div className="flex min-h-9 items-center gap-2">
          <Checkbox id="vault-revisions-mine" checked={mine} onCheckedChange={(value) => update({ mine: value === true ? "true" : null })} />
          <Label htmlFor="vault-revisions-mine" className="font-normal">
            Only things I own
          </Label>
        </div>
      </div>
      {entityType && entityId && (
        <div className="flex flex-wrap items-center gap-2 rounded-xl border bg-muted/40 p-3 text-sm" data-testid="vault-revisions-item">
          <p className="min-w-0 flex-1">Showing the revisions of one {noun}.</p>
          {href && (
            <Button asChild size="sm" variant="outline">
              <Link href={href}>Open the {noun}</Link>
            </Button>
          )}
          <Button size="sm" variant="ghost" onClick={() => update({ entity_id: null })}>
            <X aria-hidden /> Show all {entityPlural(entityType).toLowerCase()}
          </Button>
        </div>
      )}
      <RevisionList
        entityType={entityType ?? undefined}
        entityId={entityId ?? undefined}
        mine={mine}
        showEntity={!entityType}
        filtered={Boolean(entityType || mine)}
        emptyText={entityId ? `No revisions of this ${noun} are kept. Sonara keeps one before each change; older ones go after the retention period.` : undefined}
      />
      <p className="text-sm text-muted-foreground text-pretty">
        A recording’s details keep their own history: open its metadata editor and choose History. A workflow’s steps are versions: open the workflow and
        choose Versions in its menu.
      </p>
    </RecoveryPage>
  );
}
