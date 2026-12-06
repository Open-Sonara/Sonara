/**
 * Sonara Migration (Phase 38), MI: the wizard's matching policy (how recordings are identified: exact identifiers
 * first, what goes to review, whether reference-only recordings are kept for what has no file; `plan.matching`) and
 * metadata conflict policy (`plan.metadata_policy`). The server validates both and applies them in every category
 * (`services/migrate/identity.py`, `services/migrate/metadata.py`).
 */
"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { toast } from "sonner";
import { useMatchThresholds } from "@/components/imports/use-match-thresholds";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { NumberInput, type Option, SelectField } from "@/components/ui/fields";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { ApiError, errorMessage } from "@/lib/api/errors";
import { migrationApi, migrationKeys } from "@/lib/migration/api";
import type { PlanView } from "@/lib/migration/types";
import type { FieldErrors } from "@/lib/utils/validation";
import type { MigrationPart, PlanPartProps } from "./types";

// --- matching (`plan.matching`) ------------------------------------------------------------------------------------

export const MATCH_METHODS = ["path", "checksum", "identifiers", "fingerprint", "metadata"] as const;
export type MatchMethod = (typeof MATCH_METHODS)[number];

const METHOD_TEXT: Record<MatchMethod, { title: string; description: string }> = {
  path: { title: "Mapped file paths", description: "The file at the path the source reports, through the source's path mappings." },
  checksum: { title: "Checksums", description: "The same file bytes, when the source reports a SHA-256 checksum." },
  identifiers: { title: "Identifiers", description: "MusicBrainz recording ids and ISRCs, only on the same version (a remix never matches its original's ISRC)." },
  fingerprint: { title: "Existing fingerprints", description: "Audio fingerprints Sonara already has. None are computed for a migration." },
  metadata: { title: "Title, artists and album", description: "Scored like imports. Off: only the methods above can match a recording." },
};

export interface MatchingDraft {
  /** Null: the server's matching setting. */
  auto: number | null;
  review: number | null;
  methods: Record<MatchMethod, boolean>;
  reviewCandidates: boolean;
  reviewUnmatched: boolean;
  referenceUnmatched: boolean;
}

function threshold(value: unknown): number | null {
  return typeof value === "number" && Number.isInteger(value) && value >= 50 && value <= 100 ? value : null;
}

function flag(value: unknown, fallback: boolean): boolean {
  return typeof value === "boolean" ? value : fallback;
}

/** A plan's stored `matching` as the form edits it (unknown or invalid values fall back like the server does). */
export function readMatching(raw: Record<string, unknown> | null | undefined): MatchingDraft {
  const value = raw ?? {};
  const methods = value.methods && typeof value.methods === "object" ? (value.methods as Record<string, unknown>) : {};
  return {
    auto: threshold(value.auto_threshold),
    review: threshold(value.review_threshold),
    methods: Object.fromEntries(MATCH_METHODS.map((m) => [m, flag(methods[m], true)])) as Record<MatchMethod, boolean>,
    reviewCandidates: flag(value.review_candidates, true),
    reviewUnmatched: flag(value.review_unmatched, false),
    referenceUnmatched: flag(value.reference_unmatched, true),
  };
}

/** The `matching` document to save: thresholds only when set (otherwise the server's setting applies). */
export function writeMatching(draft: MatchingDraft): Record<string, unknown> {
  return {
    ...(draft.auto !== null ? { auto_threshold: draft.auto } : {}),
    ...(draft.review !== null ? { review_threshold: draft.review } : {}),
    methods: { ...draft.methods },
    review_candidates: draft.reviewCandidates,
    review_unmatched: draft.reviewUnmatched,
    reference_unmatched: draft.referenceUnmatched,
  };
}

/** The same checks as the server (`identity.validate_matching`), keyed like its errors. */
export function validateMatchingDraft(draft: MatchingDraft, defaults: { auto: number; review: number }): FieldErrors {
  const errors: FieldErrors = {};
  for (const [key, value] of [["matching.auto_threshold", draft.auto], ["matching.review_threshold", draft.review]] as const) {
    if (value !== null && (Number.isNaN(value) || !Number.isInteger(value) || value < 50 || value > 100)) errors[key] = "A whole number from 50 to 100.";
  }
  const auto = draft.auto ?? defaults.auto;
  const review = draft.review ?? defaults.review;
  if (!errors["matching.auto_threshold"] && !errors["matching.review_threshold"] && review > auto) {
    errors["matching.review_threshold"] = `At most the automatic score (${auto}).`;
  }
  if (!Object.values(draft.methods).some(Boolean)) errors["matching.methods"] = "Turn on at least one way to recognize recordings.";
  return errors;
}

// --- metadata (`plan.metadata_policy`) -----------------------------------------------------------------------------

export const METADATA_MODES = ["preserve", "fill_missing", "prefer_source", "prefer_verified", "merge_compatible", "prefer_providers", "ask"] as const;
export type MetadataMode = (typeof METADATA_MODES)[number];

export const METADATA_MODE_OPTIONS: Option<MetadataMode>[] = [
  { value: "preserve", label: "Keep Sonara's metadata", description: "Nothing changes. The source's values are remembered, not applied." },
  { value: "fill_missing", label: "Fill in what's missing", description: "Only empty fields (and placeholders such as “Unknown Artist”) take the source's value." },
  { value: "prefer_source", label: "Use the source's metadata", description: "The source's values replace Sonara's. Undoable, and approving it needs a confirmation." },
  { value: "prefer_verified", label: "Use the source's when verified", description: "Replaced only for recordings matched by MusicBrainz id or ISRC, never over a verified provider's value; otherwise fills empty fields." },
  { value: "merge_compatible", label: "Merge compatible values", description: "Fills empty fields and adds artists the source credits on top of Sonara's. Never replaces." },
  { value: "prefer_providers", label: "Prefer metadata providers", description: "Fills empty fields and leaves the rest to Sonara's metadata providers." },
  { value: "ask", label: "Ask me about differences", description: "Fills empty fields; every other difference waits for you in the review queue." },
];

export const METADATA_FIELDS = ["title", "artists", "album", "track_number", "disc_number", "year", "isrc", "explicit", "composer", "genres", "artwork"] as const;
export type MetadataField = (typeof METADATA_FIELDS)[number];

const FIELD_LABELS: Record<MetadataField, string> = {
  title: "Title",
  artists: "Artists",
  album: "Album",
  track_number: "Track number",
  disc_number: "Disc number",
  year: "Year",
  isrc: "ISRC",
  explicit: "Explicit",
  composer: "Composer",
  genres: "Genres",
  artwork: "Artwork",
};

export interface MetadataDraft {
  mode: MetadataMode;
  fields: Partial<Record<MetadataField, MetadataMode>>;
  overrideLocks: MetadataField[];
}

function isMode(value: unknown): value is MetadataMode {
  return typeof value === "string" && (METADATA_MODES as readonly string[]).includes(value);
}

function isField(value: unknown): value is MetadataField {
  return typeof value === "string" && (METADATA_FIELDS as readonly string[]).includes(value);
}

export function readMetadataPolicy(raw: Record<string, unknown> | null | undefined): MetadataDraft {
  const value = raw ?? {};
  const fields: Partial<Record<MetadataField, MetadataMode>> = {};
  if (value.fields && typeof value.fields === "object") {
    for (const [name, mode] of Object.entries(value.fields as Record<string, unknown>)) if (isField(name) && isMode(mode)) fields[name] = mode;
  }
  const locks = Array.isArray(value.override_locks) ? value.override_locks.filter(isField) : [];
  return { mode: isMode(value.mode) ? value.mode : "preserve", fields, overrideLocks: METADATA_FIELDS.filter((f) => locks.includes(f)) };
}

export function writeMetadataPolicy(draft: MetadataDraft): Record<string, unknown> {
  const fields = Object.fromEntries(METADATA_FIELDS.filter((f) => draft.fields[f] && draft.fields[f] !== draft.mode).map((f) => [f, draft.fields[f]]));
  return { mode: draft.mode, fields, ...(draft.overrideLocks.length ? { override_locks: [...draft.overrideLocks] } : {}) };
}

const REPLACING: readonly MetadataMode[] = ["prefer_source", "prefer_verified", "merge_compatible"];

/** Whether the policy can change values Sonara has (the preview lists such changes as a step to confirm). */
export function replacesMetadata(draft: MetadataDraft): boolean {
  return REPLACING.includes(draft.mode) || Object.values(draft.fields).some((m) => m !== undefined && REPLACING.includes(m)) || draft.overrideLocks.length > 0;
}

/** Field errors the form shows next to a control; others are listed under the form. */
const SHOWN_ERRORS = new Set(["matching.auto_threshold", "matching.review_threshold", "matching.methods"]);

function same(a: unknown, b: unknown): boolean {
  return JSON.stringify(a) === JSON.stringify(b);
}

// --- the part ------------------------------------------------------------------------------------------------------

function MatchingPart({ plan, canManage, disabled, onSaved }: PlanPartProps) {
  const defaults = useMatchThresholds();
  const queryClient = useQueryClient();
  const [matching, setMatching] = useState(() => readMatching(plan.matching));
  const [metadata, setMetadata] = useState(() => readMetadataPolicy(plan.metadata_policy));
  const [serverErrors, setServerErrors] = useState<FieldErrors>({});
  const [seen, setSeen] = useState(plan.updated_at);
  if (plan.updated_at !== seen) {
    // The plan changed elsewhere (another step, another tab): show what's stored.
    setSeen(plan.updated_at);
    setMatching(readMatching(plan.matching));
    setMetadata(readMetadataPolicy(plan.metadata_policy));
    setServerErrors({});
  }

  const errors = { ...serverErrors, ...validateMatchingDraft(matching, defaults) };
  const otherErrors = Object.entries(serverErrors).filter(([key]) => !SHOWN_ERRORS.has(key));
  const dirty =
    !same(writeMatching(matching), writeMatching(readMatching(plan.matching))) ||
    (canManage && !same(writeMetadataPolicy(metadata), writeMetadataPolicy(readMetadataPolicy(plan.metadata_policy))));

  const save = useMutation({
    mutationFn: () => migrationApi.updatePlan(plan.id, { matching: writeMatching(matching), ...(canManage ? { metadata_policy: writeMetadataPolicy(metadata) } : {}) }),
    onSuccess: (saved: PlanView) => {
      queryClient.setQueryData(migrationKeys.plan(plan.id), saved);
      void queryClient.invalidateQueries({ queryKey: migrationKeys.plans });
      setServerErrors({});
      toast.success("Matching saved.");
      onSaved?.(saved);
    },
    onError: (error) => {
      if (error instanceof ApiError && Object.keys(error.fieldErrors).length) setServerErrors(error.fieldErrors);
      else toast.error(errorMessage(error, "Couldn't save the matching options."));
    },
  });

  const editMatching = (change: Partial<MatchingDraft>) => {
    setServerErrors({});
    setMatching((current) => ({ ...current, ...change }));
  };
  const locked = disabled || save.isPending;
  const modeText = METADATA_MODE_OPTIONS.find((o) => o.value === metadata.mode)?.description;

  return (
    <form
      className="grid gap-6"
      onSubmit={(event) => {
        event.preventDefault();
        if (!Object.keys(validateMatchingDraft(matching, defaults)).length) save.mutate();
      }}
    >
      <section className="grid gap-4" aria-labelledby="matching-recognize">
        <div className="grid gap-1">
          <h3 id="matching-recognize" className="text-sm font-semibold">
            Recognizing recordings
          </h3>
          <p className="text-[0.8rem] text-muted-foreground">
            Exact matches (the same file or the same bytes) and identifiers come first. Different versions (live, remix, cover, nightcore…) are never
            matched to each other, and decisions you make in the review queue stay for later runs and syncs.
          </p>
        </div>
        <div className="grid gap-4 sm:grid-cols-2">
          <FormField
            label="Automatic match at"
            optional
            error={errors["matching.auto_threshold"]}
            hint={`Recordings scoring this or more by title, artists, album and duration match without asking. Empty: the server's setting (${defaults.auto}).`}
          >
            {(control) => (
              <NumberInput
                {...control}
                value={matching.auto}
                placeholder={String(defaults.auto)}
                disabled={locked}
                onValueChange={(v) => editMatching({ auto: Number.isNaN(v) ? null : v })}
                suffix="/ 100"
              />
            )}
          </FormField>
          <FormField
            label="Suggest for review at"
            optional
            error={errors["matching.review_threshold"]}
            hint={`Between this and the automatic score, the candidates wait for you. Below it, a recording counts as not in the library. Empty: the server's setting (${defaults.review}).`}
          >
            {(control) => (
              <NumberInput
                {...control}
                value={matching.review}
                placeholder={String(defaults.review)}
                disabled={locked}
                onValueChange={(v) => editMatching({ review: Number.isNaN(v) ? null : v })}
                suffix="/ 100"
              />
            )}
          </FormField>
        </div>
        <fieldset className="grid" aria-describedby={errors["matching.methods"] ? "matching-methods-error" : undefined}>
          <legend className="text-sm font-medium">What may recognize a recording</legend>
          <div className="divide-y">
            {MATCH_METHODS.map((method) => (
              <SwitchRow
                key={method}
                title={METHOD_TEXT[method].title}
                description={METHOD_TEXT[method].description}
                disabled={locked}
                control={(props) => (
                  <Switch
                    {...props}
                    checked={matching.methods[method]}
                    disabled={locked}
                    onCheckedChange={(checked) => editMatching({ methods: { ...matching.methods, [method]: checked } })}
                  />
                )}
              />
            ))}
          </div>
          {errors["matching.methods"] && (
            <p id="matching-methods-error" className="text-[0.8rem] text-destructive" role="alert">
              {errors["matching.methods"]}
            </p>
          )}
        </fieldset>
        <div className="divide-y">
          <SwitchRow
            title="Ask about close candidates"
            description="Recordings between the two scores, and identifiers pointing at another version, go to the review queue with their candidates. Off: they stay unmatched."
            disabled={locked}
            control={(props) => <Switch {...props} checked={matching.reviewCandidates} disabled={locked} onCheckedChange={(checked) => editMatching({ reviewCandidates: checked })} />}
          />
          <SwitchRow
            title="Ask about recordings with no candidate"
            description="Each recording Sonara couldn't find becomes a review item, so you can match it by hand."
            disabled={locked}
            control={(props) => <Switch {...props} checked={matching.reviewUnmatched} disabled={locked} onCheckedChange={(checked) => editMatching({ reviewUnmatched: checked })} />}
          />
          <SwitchRow
            title="Keep references for what isn't in the library"
            description="The library step keeps a recording it couldn't find (title, artists, identifiers) so it matches by itself when the music arrives. Nothing is downloaded."
            disabled={locked}
            control={(props) => <Switch {...props} checked={matching.referenceUnmatched} disabled={locked} onCheckedChange={(checked) => editMatching({ referenceUnmatched: checked })} />}
          />
        </div>
      </section>

      {canManage && (
        <section className="grid gap-4" aria-labelledby="matching-metadata">
          <div className="grid gap-1">
            <h3 id="matching-metadata" className="text-sm font-semibold">
              Metadata from the source
            </h3>
            <p className="text-[0.8rem] text-muted-foreground">
              Used when the Metadata or Artwork category is imported. Changes go into each track&apos;s metadata history and can be undone there or by rolling the
              job back; a field someone edited stays as it is unless you choose otherwise below. File tags are never written.
            </p>
          </div>
          <FormField label="Policy" hint={modeText}>
            {(control) => (
              <SelectField
                {...control}
                value={metadata.mode}
                options={METADATA_MODE_OPTIONS}
                disabled={locked}
                onValueChange={(mode) => {
                  setServerErrors({});
                  setMetadata((current) => ({ ...current, mode }));
                }}
              />
            )}
          </FormField>
          {plan.mode === "advanced" && (
            <FieldRules
              draft={metadata}
              disabled={locked}
              onChange={(next) => {
                setServerErrors({});
                setMetadata(next);
              }}
            />
          )}
          {replacesMetadata(metadata) && (
            <p className="text-[0.8rem] text-muted-foreground" role="note">
              This policy can change values Sonara already has. When the preview finds such changes, approving it asks you to confirm them.
            </p>
          )}
        </section>
      )}

      <div className="flex items-center gap-3">
        <Button type="submit" disabled={locked || !dirty || Object.keys(validateMatchingDraft(matching, defaults)).length > 0}>
          {save.isPending ? "Saving…" : "Save matching"}
        </Button>
        {dirty && !save.isPending && <span className="text-[0.8rem] text-muted-foreground">Unsaved changes</span>}
      </div>
      {otherErrors.length > 0 && (
        <ul className="grid gap-1 text-[0.8rem] text-destructive" role="alert">
          {otherErrors.map(([key, message]) => (
            <li key={key}>{message}</li>
          ))}
        </ul>
      )}
    </form>
  );
}

function FieldRules({ draft, disabled, onChange }: { draft: MetadataDraft; disabled?: boolean; onChange: (next: MetadataDraft) => void }) {
  const options: Option<MetadataMode | "default">[] = [{ value: "default", label: "Same as the policy" }, ...METADATA_MODE_OPTIONS];
  return (
    <fieldset className="grid gap-3">
      <legend className="text-sm font-medium">Per field</legend>
      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
        {METADATA_FIELDS.map((field) => {
          const lockId = `matching-override-${field}`;
          return (
            <div key={field} className="grid gap-2 rounded-lg border p-3">
              <FormField label={FIELD_LABELS[field]}>
                {(control) => (
                  <SelectField
                    {...control}
                    value={draft.fields[field] ?? "default"}
                    options={field === "artwork" ? options.filter((o) => o.value === "default" || o.value === "preserve") : options}
                    disabled={disabled}
                    onValueChange={(value) => {
                      const fields = { ...draft.fields };
                      if (value === "default") delete fields[field];
                      else fields[field] = value;
                      onChange({ ...draft, fields });
                    }}
                  />
                )}
              </FormField>
              <div className="flex items-center gap-2">
                <Checkbox
                  id={lockId}
                  checked={draft.overrideLocks.includes(field)}
                  disabled={disabled}
                  onCheckedChange={(checked) =>
                    onChange({
                      ...draft,
                      overrideLocks: METADATA_FIELDS.filter((f) => (f === field ? checked === true : draft.overrideLocks.includes(f))),
                    })
                  }
                />
                <Label htmlFor={lockId} className="text-[0.8rem] font-normal">
                  Change it even where someone edited it
                </Label>
              </div>
            </div>
          );
        })}
      </div>
    </fieldset>
  );
}

/** Wizard step `matching`: identity and metadata policies. */
export const Matching: MigrationPart<PlanPartProps> = { available: true, owner: "MI", heading: "Matching", Component: MatchingPart };
