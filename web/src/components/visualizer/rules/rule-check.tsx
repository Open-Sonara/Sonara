"use client";

/**
 * Sonara Visualizer (Phase 44), U2: "Which rule would match?" For the song that plays here, or one searched for: now, on this
 * device. Every rule condition by condition (what Sonara knows about the song next to it), and what would show and why.
 */
import { Check, X } from "lucide-react";
import { useId, useState } from "react";
import { EntityPicker, useEntityLists } from "@/components/flow/editor/entity-picker";
import { Button } from "@/components/ui/button";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { ToneBadge } from "@/components/ui/tone-badge";
import { errorMessage } from "@/lib/api/errors";
import { useCurrentUser } from "@/lib/auth/auth-provider";
import { readStoredDeviceId } from "@/lib/connect/device-info";
import { useRuleCheck } from "@/lib/viz-app/center/use-rules";
import { selectCurrentEntry, usePlayerStore } from "@/stores/player-store";

/** Why a rule that fits is passed over (the server's codes), as a sentence. */
const SKIPPED: Record<string, string> = {
  missing: "What it shows isn’t there any more, or no longer shared with you.",
  category: "What it shows is of a kind you switched off.",
  strong: "What it shows flashes strongly, and strong flashing isn’t allowed on this device.",
  empty: "Nothing in its collection can be shown here.",
};

const NO_LISTS = new Set<string>();

export function RuleCheck() {
  const id = useId();
  const playing = usePlayerStore((s) => selectCurrentEntry(s)?.track ?? null);
  const [which, setWhich] = useState<"playing" | "other">(playing ? "playing" : "other");
  const [other, setOther] = useState<string | null>(null);
  const [names, setNames] = useState<Record<string, string>>({});
  const lists = useEntityLists(NO_LISTS, undefined);
  const check = useRuleCheck();
  const user = useCurrentUser();
  const track = which === "playing" ? (playing?.id ?? null) : other;
  const run = () => {
    if (!track) return;
    const device = user ? readStoredDeviceId(user.id) : null;
    check.mutate({ track_id: track, timezone: Intl.DateTimeFormat().resolvedOptions().timeZone, ...(device ? { device_id: device } : {}) });
  };
  const result = check.data;
  return (
    <section aria-labelledby={`${id}-title`} className="grid gap-3 rounded-xl border p-4" data-testid="viz-rule-check">
      <div className="grid gap-0.5">
        <h3 id={`${id}-title`} className="text-base font-semibold tracking-tight">
          Which rule would match?
        </h3>
        <p className="text-sm text-muted-foreground">For a song, now, on this device.</p>
      </div>
      <RadioGroup value={which} onValueChange={(v) => setWhich(v as "playing" | "other")} className="grid gap-2">
        <div className="flex items-center gap-3">
          <RadioGroupItem value="playing" id={`${id}-playing`} disabled={!playing} />
          <label htmlFor={`${id}-playing`} className="min-w-0 truncate text-sm">
            {playing ? `The song that plays: ${playing.title}` : "The song that plays (nothing plays now)"}
          </label>
        </div>
        <div className="flex flex-wrap items-center gap-3">
          <RadioGroupItem value="other" id={`${id}-other`} />
          <label htmlFor={`${id}-other`} className="text-sm">
            Another song
          </label>
        </div>
      </RadioGroup>
      {which === "other" && (
        <div className="max-w-md pl-7">
          <EntityPicker type="track" value={other} onChange={setOther} label="Song" lists={lists} labels={names} onLabel={(tid, name) => setNames((all) => ({ ...all, [tid]: name }))} />
        </div>
      )}
      <Button variant="outline" className="justify-self-start" onClick={run} disabled={!track || check.isPending} data-testid="viz-rule-check-run">
        {check.isPending ? "Asking…" : "Check"}
      </Button>
      {check.isError && (
        <p className="text-sm text-destructive" role="alert">
          {errorMessage(check.error, "Couldn’t ask the server.")}
        </p>
      )}
      {result && (
        <div className="grid gap-3" aria-live="polite" data-testid="viz-rule-check-result">
          <p className="text-sm">
            <span className="font-medium">It would show {result.pick.preset?.name ?? result.pick.collection?.name ?? "what your settings say"}.</span> <span className="text-muted-foreground">{result.pick.reason}</span>
          </p>
          {result.test.length > 0 && (
            <ol className="grid gap-2">
              {result.test.map((rule, index) => (
                <li key={rule.id ?? index} className={`grid gap-1 rounded-lg border p-3 text-sm ${rule.wins ? "border-brand/60" : ""}`}>
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-medium">{rule.name}</span>
                    {rule.wins ? (
                      <ToneBadge tone="good">Decides</ToneBadge>
                    ) : !rule.enabled ? (
                      <ToneBadge tone="neutral">Off</ToneBadge>
                    ) : rule.fits && rule.skipped ? (
                      <ToneBadge tone="warning">Fits, passed over</ToneBadge>
                    ) : rule.fits ? (
                      <ToneBadge tone="neutral">Fits, comes later</ToneBadge>
                    ) : (
                      <ToneBadge tone="neutral">Doesn’t fit</ToneBadge>
                    )}
                  </div>
                  {rule.skipped && <p className="text-xs text-muted-foreground">{SKIPPED[rule.skipped] ?? "What it shows can’t be shown here."}</p>}
                  <ul className="grid gap-0.5">
                    {rule.conditions.map((c, i) => (
                      <li key={i} className="flex items-start gap-1.5 text-xs">
                        {c.fits ? <Check aria-hidden className="mt-px size-3.5 shrink-0 text-success" /> : <X aria-hidden className="mt-px size-3.5 shrink-0 text-muted-foreground" />}
                        <span>
                          <span className="sr-only">{c.fits ? "Fits: " : "Doesn’t fit: "}</span>
                          {c.says}
                          <span className="text-muted-foreground"> · {c.known === null ? "not known here" : `it’s ${c.known}`}</span>
                        </span>
                      </li>
                    ))}
                  </ul>
                </li>
              ))}
            </ol>
          )}
        </div>
      )}
    </section>
  );
}
