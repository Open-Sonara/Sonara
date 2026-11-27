"use client";

import { Plus, X } from "lucide-react";
import { useState, type KeyboardEvent } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { COMMON_LANGUAGES, languageLabel, normalizeLanguageCode } from "@/lib/metadata/languages";

/** BCP 47 codes as labelled chips, with a code input and one-click common languages. */
export function LanguageInput({
  value,
  onChange,
  id,
  invalid,
  describedBy,
  max = 10,
}: {
  value: string[];
  onChange: (codes: string[]) => void;
  id?: string;
  invalid?: boolean;
  describedBy?: string;
  max?: number;
}) {
  const [draft, setDraft] = useState("");
  const [error, setError] = useState<string | null>(null);
  const has = (code: string) => value.some((v) => v.toLowerCase() === code.toLowerCase());
  const add = (raw: string) => {
    if (!raw.trim()) return;
    const code = normalizeLanguageCode(raw);
    if (!code) return setError(`“${raw.trim()}” isn’t a language code. Use codes like en, ja, pt-BR or zxx (instrumental).`);
    setError(null);
    if (!has(code) && value.length < max) onChange([...value, code]);
    setDraft("");
  };
  const onKeyDown = (event: KeyboardEvent<HTMLInputElement>) => {
    if (event.key === "Enter") {
      event.preventDefault();
      add(draft);
    }
  };
  const suggestions = COMMON_LANGUAGES.filter((c) => !has(c));
  return (
    <div className="grid min-w-0 gap-2">
      {value.length > 0 && (
        <ul className="flex flex-wrap gap-1.5" aria-label="Selected languages">
          {value.map((code) => (
            <li key={code}>
              <span className="inline-flex h-7 max-w-full items-center gap-1.5 rounded-full border bg-muted/50 pl-2.5 pr-1 text-xs font-medium">
                <span className="truncate">{languageLabel(code)}</span>
                <span className="font-mono text-[0.65rem] text-muted-foreground">{code}</span>
                <button
                  type="button"
                  onClick={() => onChange(value.filter((v) => v !== code))}
                  className="grid size-5 place-items-center rounded-full text-muted-foreground outline-none hover:bg-accent hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring"
                  aria-label={`Remove ${languageLabel(code)}`}
                >
                  <X className="size-3" aria-hidden />
                </button>
              </span>
            </li>
          ))}
        </ul>
      )}
      <div className="flex min-w-0 gap-2">
        <Input
          id={id}
          value={draft}
          onChange={(e) => {
            setDraft(e.target.value);
            setError(null);
          }}
          onKeyDown={onKeyDown}
          placeholder={value.length >= max ? `Up to ${max}` : "Language code, e.g. ja or pt-BR"}
          disabled={value.length >= max}
          aria-invalid={invalid || Boolean(error) || undefined}
          aria-describedby={describedBy}
          className="min-w-0 flex-1 font-mono sm:max-w-60"
          spellCheck={false}
          autoComplete="off"
        />
        <Button type="button" variant="outline" size="icon" onClick={() => add(draft)} disabled={!draft.trim() || value.length >= max} aria-label="Add language">
          <Plus aria-hidden />
        </Button>
      </div>
      {draft.trim() && normalizeLanguageCode(draft) && <p className="text-xs text-muted-foreground">{languageLabel(draft)}</p>}
      {error && (
        <p role="alert" className="text-[0.8rem] text-destructive">
          {error}
        </p>
      )}
      {suggestions.length > 0 && value.length < max && (
        <div className="flex flex-wrap gap-1" aria-label="Common languages">
          {suggestions.map((code) => (
            <button
              key={code}
              type="button"
              onClick={() => add(code)}
              className="h-6 rounded-full border border-dashed px-2 text-xs text-muted-foreground outline-none hover:border-foreground/40 hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring"
            >
              + {languageLabel(code)}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}
