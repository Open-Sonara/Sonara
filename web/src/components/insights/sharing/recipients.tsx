"use client";

/** Sonara Insights (Phase 43), W5: with whom something is shared on this server: people somebody looks up, or everyone with a role. */
import { useQuery } from "@tanstack/react-query";
import { Search, UserPlus, X } from "lucide-react";
import { useId, useState } from "react";
import { Button } from "@/components/ui/button";
import { SelectField } from "@/components/ui/fields";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { playlistsApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { personName } from "@/lib/playlists/sharing";
import { useDebouncedValue } from "@/lib/utils/use-debounced-value";

export const MAX_PEOPLE = 20;

export interface Recipients {
  by: "people" | "role";
  people: { id: string; name: string }[];
  role: string;
}

export const NOBODY: Recipients = { by: "people", people: [], role: "" };

export const hasRecipients = (r: Recipients): boolean => (r.by === "people" ? r.people.length > 0 : r.role !== "");
export const asInput = (r: Recipients): { user_ids: string[] } | { role: string } => (r.by === "people" ? { user_ids: r.people.map((p) => p.id) } : { role: r.role });

function PersonSearch({ chosen, onAdd }: { chosen: Recipients["people"]; onAdd: (person: { id: string; name: string }) => void }) {
  const user = useCurrentUser();
  const [query, setQuery] = useState("");
  const q = useDebouncedValue(query.trim(), 250);
  const full = chosen.length >= MAX_PEOPLE;
  const found = useQuery({ queryKey: queryKeys.people(q), queryFn: ({ signal }) => playlistsApi.people(q, signal), enabled: q.length > 0, staleTime: 30_000 });
  const taken = new Set([user.id, ...chosen.map((p) => p.id)]);
  const results = (found.data?.items ?? []).filter((p) => !taken.has(p.id));
  return (
    <div className="grid gap-2">
      <FormField label="Add people" hint={full ? `At most ${MAX_PEOPLE} people for one share.` : undefined}>
        {(c) => (
          <div className="relative">
            <Search className="pointer-events-none absolute top-1/2 left-2.5 size-4 -translate-y-1/2 text-muted-foreground" aria-hidden />
            <Input {...c} value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Name or username" className="pl-8" autoComplete="off" disabled={full} data-testid="share-search" />
          </div>
        )}
      </FormField>
      {q.length > 0 && !full && (
        <ul className="grid gap-0.5" aria-label="People found" aria-busy={found.isFetching || undefined}>
          {found.isPending ? (
            <li className="px-1 text-sm text-muted-foreground">Searching…</li>
          ) : found.isError ? (
            <li className="px-1 text-sm text-destructive">{errorMessage(found.error, "Couldn’t search for people.")}</li>
          ) : results.length === 0 ? (
            <li className="px-1 text-sm text-muted-foreground">Nobody else matches.</li>
          ) : (
            results.map((p) => (
              <li key={p.id}>
                <button
                  type="button"
                  className="flex min-h-11 w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left text-sm outline-none hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring"
                  onClick={() => {
                    onAdd({ id: p.id, name: personName(p) });
                    setQuery("");
                  }}
                  data-testid="share-person"
                >
                  <UserPlus className="size-4 shrink-0 text-muted-foreground" aria-hidden />
                  <span className="truncate font-medium">{personName(p)}</span>
                  <span className="truncate text-xs text-muted-foreground">@{p.username}</span>
                </button>
              </li>
            ))
          )}
        </ul>
      )}
    </div>
  );
}

export function RecipientPicker({ value, onChange, roles }: { value: Recipients; onChange: (value: Recipients) => void; roles: readonly { code: string; name: string }[] }) {
  const canSearch = hasPermission(useCurrentUser(), "playlists.create");
  const id = useId();
  const by = canSearch ? value.by : "role";
  const set = (changes: Partial<Recipients>) => onChange({ ...value, by, ...changes });
  return (
    <div className="grid content-start gap-3">
      {canSearch && roles.length > 0 && (
        <RadioGroup value={by} onValueChange={(next) => set({ by: next as Recipients["by"] })} aria-label="Share with" className="flex flex-wrap gap-x-6 gap-y-2">
          {(["people", "role"] as const).map((one) => (
            <div key={one} className="flex min-h-6 items-center gap-2">
              <RadioGroupItem value={one} id={`${id}-${one}`} />
              <Label htmlFor={`${id}-${one}`} className="font-normal">
                {one === "people" ? "People I choose" : "Everyone with a role"}
              </Label>
            </div>
          ))}
        </RadioGroup>
      )}
      {by === "role" ? (
        <FormField label="Role" hint="Also people who get this role later, as long as you share it.">
          {(c) => <SelectField {...c} value={value.role} onValueChange={(role) => set({ role })} options={roles.map((r) => ({ value: r.code, label: r.name }))} placeholder="Choose a role" />}
        </FormField>
      ) : (
        <>
          <PersonSearch chosen={value.people} onAdd={(person) => set({ people: [...value.people, person].slice(0, MAX_PEOPLE) })} />
          {value.people.length > 0 && (
            <ul className="flex flex-wrap gap-1.5" aria-label="Will be shared with">
              {value.people.map((p) => (
                <li key={p.id} className="inline-flex max-w-full min-w-0 items-center gap-1 rounded-full border bg-background py-0.5 pr-0.5 pl-2.5 text-sm">
                  <span className="truncate" dir="auto">
                    {p.name}
                  </span>
                  <Button type="button" variant="ghost" size="icon-xs" className="rounded-full" aria-label={`Remove ${p.name}`} onClick={() => set({ people: value.people.filter((x) => x.id !== p.id) })}>
                    <X aria-hidden />
                  </Button>
                </li>
              ))}
            </ul>
          )}
        </>
      )}
    </div>
  );
}
