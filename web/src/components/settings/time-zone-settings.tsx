"use client";

import { Globe2 } from "lucide-react";
import { useId, useMemo, useState, type FormEvent } from "react";
import { Button } from "@/components/ui/button";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { browserTimeZone, looksLikeTimeZone, timeZones } from "@/lib/rewind/rewind";
import { SettingsSection } from "./settings-section";
import { useSavePreferences } from "./use-preferences";

/** "14:05" in a zone, or null when the browser doesn't know it. */
function timeIn(zone: string): string | null {
  try {
    return new Intl.DateTimeFormat("en-GB", { timeZone: zone, hour: "2-digit", minute: "2-digit", weekday: "short" }).format(new Date());
  } catch {
    return null;
  }
}

/**
 * The user's IANA time zone (Phase 13 preference, Phase 27 control): where Rewind's days, weeks, months and years
 * begin, and anything else the server works out in the listener's time. Any zone can be chosen; UTC when unset.
 */
export function TimeZoneSettings() {
  const { preferences, save, mutation } = useSavePreferences();
  const saved = preferences?.timezone ?? null;
  const zones = useMemo(() => (typeof window === "undefined" ? [] : timeZones()), []);
  const device = useMemo(() => (typeof window === "undefined" ? null : browserTimeZone()), []);
  const [value, setValue] = useState(saved ?? "");
  const [error, setError] = useState<string | null>(null);
  const listId = useId();
  const trimmed = value.trim();
  const dirty = trimmed !== (saved ?? "");
  const now = trimmed && looksLikeTimeZone(trimmed) ? timeIn(trimmed) : null;

  const store = async (zone: string | null) => {
    setError(null);
    const ok = await save({ timezone: zone }, { successMessage: zone ? `Time zone set to ${zone}.` : "Time zone cleared: UTC is used." });
    if (ok) setValue(zone ?? "");
  };
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (!trimmed) return void store(null);
    if (!looksLikeTimeZone(trimmed) || (zones.length > 0 && !zones.includes(trimmed)) || timeIn(trimmed) === null) {
      return setError("Choose a zone from the list, such as Europe/Berlin or America/New_York.");
    }
    void store(trimmed);
  };

  return (
    <form onSubmit={submit} noValidate>
      <SettingsSection
        id="time-zone"
        title="Time zone"
        description="Where your days begin for things Sonara works out on the server, such as Rewind’s weeks, months and years. UTC when none is set. Saved Rewinds keep the zone they were made in until you regenerate them."
        footer={
          <>
            {device && device !== saved && (
              <Button type="button" variant="ghost" disabled={mutation.isPending} onClick={() => void store(device)} data-testid="timezone-use-device">
                Use this device’s zone ({device})
              </Button>
            )}
            {saved && (
              <Button type="button" variant="ghost" disabled={mutation.isPending} onClick={() => void store(null)}>
                Use UTC
              </Button>
            )}
            <Button type="submit" disabled={!dirty || mutation.isPending} data-testid="timezone-save">
              {mutation.isPending ? "Saving…" : "Save time zone"}
            </Button>
          </>
        }
      >
        <div className="grid gap-3">
          <p className="flex items-center gap-2 text-sm">
            <Globe2 className="size-4 text-muted-foreground" aria-hidden /> Now: <span className="font-medium" data-testid="timezone-current">{saved ?? "UTC (not set)"}</span>
          </p>
          <FormField
            label="Zone"
            error={error}
            hint={now ? `It’s ${now} there now.` : zones.length > 0 ? "Start typing a city or region, like Berlin or Tokyo." : "An IANA zone name, like Europe/Berlin."}
            className="max-w-md"
          >
            {(control) => (
              <Input
                {...control}
                list={zones.length > 0 ? listId : undefined}
                value={value}
                onChange={(e) => {
                  setValue(e.target.value);
                  setError(null);
                }}
                placeholder="Europe/Berlin"
                autoComplete="off"
                spellCheck={false}
                maxLength={64}
                data-testid="timezone-input"
              />
            )}
          </FormField>
          {zones.length > 0 && (
            <datalist id={listId}>
              {zones.map((z) => (
                <option key={z} value={z} />
              ))}
            </datalist>
          )}
        </div>
      </SettingsSection>
    </form>
  );
}
