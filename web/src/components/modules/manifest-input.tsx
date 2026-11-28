"use client";

import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { Textarea } from "@/components/ui/textarea";
import type { ManifestSource } from "@/lib/api/types";
import { isApiError } from "@/lib/api/errors";

export type ManifestDraft = { mode: "json" | "url"; json: string; url: string };

export const EMPTY_MANIFEST: ManifestDraft = { mode: "json", json: "", url: "" };

/** The request body for a draft, or what's wrong with it before asking the server. */
export function manifestSource(draft: ManifestDraft): { source: ManifestSource | null; problem: string | null } {
  if (draft.mode === "url") {
    const url = draft.url.trim();
    if (!/^https?:\/\/\S+$/i.test(url)) return { source: null, problem: "Enter the manifest’s address (http:// or https://)." };
    return { source: { manifest_url: url }, problem: null };
  }
  const text = draft.json.trim();
  if (!text) return { source: null, problem: "Paste the manifest JSON." };
  try {
    const parsed: unknown = JSON.parse(text);
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) return { source: null, problem: "The manifest must be a JSON object ({ … })." };
    return { source: { manifest: parsed as Record<string, unknown> }, problem: null };
  } catch (error) {
    return { source: null, problem: `This isn’t valid JSON: ${error instanceof Error ? error.message : "check the brackets and quotes"}.` };
  }
}

/** Field errors from the server, keeping their manifest paths (`manifest.frontend.sidebar.0.source`). */
export function manifestErrors(error: unknown): { path: string; message: string }[] {
  if (!isApiError(error)) return [];
  return Object.entries(error.fields).flatMap(([path, messages]) => messages.map((message) => ({ path, message })));
}

export function ManifestInput({ value, onChange, idPrefix = "manifest" }: { value: ManifestDraft; onChange: (v: ManifestDraft) => void; idPrefix?: string }) {
  return (
    <div className="grid gap-3">
      <RadioGroup value={value.mode} onValueChange={(mode) => onChange({ ...value, mode: mode as ManifestDraft["mode"] })} aria-label="Where the manifest comes from" className="flex flex-wrap gap-4">
        <div className="flex items-center gap-2">
          <RadioGroupItem id={`${idPrefix}-json`} value="json" />
          <Label htmlFor={`${idPrefix}-json`} className="font-normal">
            Paste the manifest
          </Label>
        </div>
        <div className="flex items-center gap-2">
          <RadioGroupItem id={`${idPrefix}-url`} value="url" />
          <Label htmlFor={`${idPrefix}-url`} className="font-normal">
            Manifest address
          </Label>
        </div>
      </RadioGroup>
      {value.mode === "json" ? (
        <div className="grid gap-1.5">
          <Label htmlFor={`${idPrefix}-text`}>Manifest JSON</Label>
          <Textarea
            id={`${idPrefix}-text`}
            value={value.json}
            onChange={(e) => onChange({ ...value, json: e.target.value })}
            rows={10}
            spellCheck={false}
            className="font-mono text-xs"
            placeholder='{ "id": "community.example.scanner", "name": "…", "version": "1.0.0", … }'
            aria-describedby={`${idPrefix}-hint`}
          />
          <p id={`${idPrefix}-hint`} className="text-xs text-muted-foreground">
            The module’s manifest.json, as its author publishes it.
          </p>
        </div>
      ) : (
        <div className="grid gap-1.5">
          <Label htmlFor={`${idPrefix}-address`}>Manifest address</Label>
          <Input
            id={`${idPrefix}-address`}
            type="url"
            inputMode="url"
            spellCheck={false}
            value={value.url}
            onChange={(e) => onChange({ ...value, url: e.target.value })}
            placeholder="http://example-module:8080/manifest.json"
          />
          <p className="text-xs text-muted-foreground">Addresses on your own network and http:// work here, since modules usually run next to Sonara.</p>
        </div>
      )}
    </div>
  );
}

export function ManifestErrorList({ errors }: { errors: { path: string; message: string }[] }) {
  if (errors.length === 0) return null;
  return (
    <div role="alert" className="grid gap-1 rounded-xl border border-destructive/40 bg-destructive/5 p-3 text-sm" data-testid="manifest-errors">
      <p className="font-medium text-destructive">The manifest has problems:</p>
      <ul className="grid gap-1">
        {errors.map((e, i) => (
          <li key={`${e.path}-${i}`} className="min-w-0 break-words">
            <code className="rounded bg-muted px-1 font-mono text-xs">{e.path}</code> {e.message}
          </li>
        ))}
      </ul>
    </div>
  );
}
