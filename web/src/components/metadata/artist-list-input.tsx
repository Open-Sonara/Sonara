"use client";

import { ArrowDown, ArrowUp, Plus, X } from "lucide-react";
import { useState, type KeyboardEvent } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { moveItem } from "@/lib/metadata/precedence";

/** An ordered list of names: reorder with the arrow buttons, remove with ×, add with Enter or the + button. */
export function ArtistListInput({
  value,
  onChange,
  id,
  label,
  placeholder = "Add an artist",
  invalid,
  describedBy,
  max = 20,
}: {
  value: string[];
  onChange: (value: string[]) => void;
  id?: string;
  label: string;
  placeholder?: string;
  invalid?: boolean;
  describedBy?: string;
  max?: number;
}) {
  const [draft, setDraft] = useState("");
  const add = () => {
    const name = draft.trim();
    if (!name || value.length >= max) return;
    if (!value.some((v) => v.toLowerCase() === name.toLowerCase())) onChange([...value, name]);
    setDraft("");
  };
  const onKeyDown = (event: KeyboardEvent<HTMLInputElement>) => {
    if (event.key === "Enter") {
      event.preventDefault();
      add();
    } else if (event.key === "Backspace" && !draft && value.length > 0) {
      onChange(value.slice(0, -1));
    }
  };
  return (
    <div className="grid min-w-0 gap-2">
      {value.length > 0 && (
        <ol className="grid gap-1" aria-label={label}>
          {value.map((name, index) => (
            <li key={`${name}-${index}`} className="flex min-w-0 items-center gap-1 rounded-lg border bg-background/40 py-1 pl-2.5 pr-1">
              <span className="w-5 shrink-0 font-mono text-[0.7rem] tabular-nums text-muted-foreground">{index + 1}</span>
              <span className="min-w-0 flex-1 truncate text-sm">{name}</span>
              <Button type="button" variant="ghost" size="icon-xs" disabled={index === 0} onClick={() => onChange(moveItem(value, index, -1))} aria-label={`Move ${name} up`}>
                <ArrowUp aria-hidden />
              </Button>
              <Button type="button" variant="ghost" size="icon-xs" disabled={index === value.length - 1} onClick={() => onChange(moveItem(value, index, 1))} aria-label={`Move ${name} down`}>
                <ArrowDown aria-hidden />
              </Button>
              <Button type="button" variant="ghost" size="icon-xs" onClick={() => onChange(value.filter((_, i) => i !== index))} aria-label={`Remove ${name}`}>
                <X aria-hidden />
              </Button>
            </li>
          ))}
        </ol>
      )}
      <div className="flex min-w-0 gap-2">
        <Input
          id={id}
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          onKeyDown={onKeyDown}
          onBlur={add}
          placeholder={value.length >= max ? `Up to ${max}` : placeholder}
          disabled={value.length >= max}
          aria-invalid={invalid || undefined}
          aria-describedby={describedBy}
          className="min-w-0 flex-1"
        />
        <Button type="button" variant="outline" size="icon" onClick={add} disabled={!draft.trim() || value.length >= max} aria-label={`Add to ${label.toLowerCase()}`}>
          <Plus aria-hidden />
        </Button>
      </div>
    </div>
  );
}
