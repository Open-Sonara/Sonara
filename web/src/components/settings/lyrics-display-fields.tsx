"use client";

import { useLyricsPrefs } from "@/components/player/use-lyrics-prefs";
import { SelectField } from "@/components/ui/fields";
import { FormField, SwitchRow } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import { LYRICS_SIZES, type LyricsAlign, type LyricsBackground, type LyricsOpenIn } from "@/lib/player/lyrics-display";

/** How lyrics are shown: where the lyrics button opens them and how the full view looks. Every choice is personal. */
export function LyricsDisplayFields({ compact = false }: { compact?: boolean }) {
  const { prefs, update } = useLyricsPrefs();
  return (
    <div className="grid gap-4" data-testid="lyrics-display-fields">
      <div className={compact ? "grid gap-3" : "grid gap-4 sm:grid-cols-2"}>
        <FormField label="The lyrics button opens">
          {(control) => (
            <SelectField<LyricsOpenIn>
              {...control}
              value={prefs.open_in}
              onValueChange={(open_in) => update({ open_in })}
              options={[
                { value: "panel", label: "The side panel" },
                { value: "page", label: "The full lyrics view" },
              ]}
            />
          )}
        </FormField>
        <FormField label="Background of the full view">
          {(control) => (
            <SelectField<LyricsBackground>
              {...control}
              value={prefs.background}
              onValueChange={(background) => update({ background })}
              options={[
                { value: "artwork", label: "A colour from the artwork" },
                { value: "theme", label: "The theme’s background" },
                { value: "custom", label: "My own colour" },
              ]}
            />
          )}
        </FormField>
        {prefs.background === "custom" && (
          <FormField label="Colour" hint="Text switches between light and dark to stay readable.">
            {(control) => <Input {...control} type="color" value={prefs.color} onChange={(e) => update({ color: e.target.value.toLowerCase() })} className="h-9 w-20 p-1" />}
          </FormField>
        )}
        <FormField label="Text size">
          {(control) => <SelectField {...control} value={prefs.size} onValueChange={(size) => update({ size })} options={LYRICS_SIZES.map(({ value, label }) => ({ value, label }))} />}
        </FormField>
        <FormField label="Alignment">
          {(control) => (
            <SelectField<LyricsAlign>
              {...control}
              value={prefs.align}
              onValueChange={(align) => update({ align })}
              options={[
                { value: "left", label: "Left" },
                { value: "center", label: "Centre" },
              ]}
            />
          )}
        </FormField>
      </div>
      <div className="grid rounded-xl border px-4">
        <SwitchRow
          title="Dim lines already sung"
          description="Otherwise they look like the lines still to come."
          control={(p) => <Switch {...p} checked={prefs.dim_past} onCheckedChange={(dim_past) => update({ dim_past })} />}
        />
        <SwitchRow
          className="border-t"
          title="Follow the song"
          description="Keep the current line in view. Scrolling by hand pauses it for a few seconds."
          control={(p) => <Switch {...p} checked={prefs.auto_scroll} onCheckedChange={(auto_scroll) => update({ auto_scroll })} />}
        />
        <SwitchRow
          className="border-t"
          title="Light up word by word"
          description="Each word fills in as it’s sung, when the lyrics have word timings."
          control={(p) => <Switch {...p} checked={prefs.word_highlight} onCheckedChange={(word_highlight) => update({ word_highlight })} />}
        />
        <SwitchRow
          className="border-t"
          title="Estimate words for lyrics timed by line"
          description="Sweeps across each line at a steady pace. It’s a guess, so it can run ahead of or behind the singer."
          control={(p) => (
            <Switch {...p} checked={prefs.estimate_words} disabled={!prefs.word_highlight} onCheckedChange={(estimate_words) => update({ estimate_words })} />
          )}
        />
      </div>
    </div>
  );
}
