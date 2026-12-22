"use client";

/**
 * Sonara Visualizer (Phase 44), editor: what a preset says about itself: name, description, author, license, tags,
 * category, and how much it flashes and moves. It can't say less than its layers and connections do (the floor, worked
 * out live); the reasons stand beside it.
 */
import { X } from "lucide-react";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { SelectField } from "@/components/ui/fields";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { CATEGORIES } from "@/lib/visualizer/scene/common";
import { LIMITS } from "@/lib/visualizer/scene/limits";
import { FLASHING, MOTIONS, type Flashing, type Motion, type PresetMeta } from "@/lib/visualizer/scene/types";
import { setAccessibility, setMeta } from "@/lib/viz-app/editor/edit";
import { FLASHING_WORDS, MOTION_WORDS, type FloorFacts } from "@/lib/viz-app/editor/facts";
import { problemsAt, sentence } from "@/lib/viz-app/editor/fields";
import type { VizCategory } from "@/lib/viz-app/types";
import { useEditor } from "./context";
import { Refused, Section } from "./parts";

const LICENSES = ["CC-BY-4.0", "CC-BY-SA-4.0", "CC-BY-NC-4.0", "CC0-1.0", "MIT", "AGPL-3.0-or-later"];

function TextField({ id, label, value, max, onCommit, problems, long, hint, optional }: { id: string; label: string; value: string; max: number; onCommit(v: string): void; problems: string[]; long?: boolean; hint?: string; optional?: boolean }) {
  const [text, setText] = useState<string | null>(null);
  const commit = () => {
    if (text !== null && text !== value) onCommit(text);
    setText(null);
  };
  const describedBy = [problems.length ? `${id}-error` : null, hint ? `${id}-hint` : null].filter(Boolean).join(" ") || undefined;
  const common = {
    id,
    value: text ?? value,
    maxLength: max,
    "aria-invalid": problems.length ? true : undefined,
    "aria-describedby": describedBy,
    onBlur: commit,
  };
  return (
    <div className="grid content-start gap-1.5">
      <label htmlFor={id} className="text-sm font-medium">
        {label}
        {optional && <span className="font-normal text-muted-foreground"> (optional)</span>}
      </label>
      {long ? <Textarea {...common} rows={3} onChange={(e) => setText(e.target.value)} /> : <Input {...common} onChange={(e) => setText(e.target.value)} onKeyDown={(e) => e.key === "Enter" && commit()} />}
      {problems.length > 0 && (
        <p id={`${id}-error`} className="text-[0.8rem] text-destructive" role="alert">
          {sentence(problems)}
        </p>
      )}
      {hint && (
        <p id={`${id}-hint`} className="text-[0.8rem] text-muted-foreground">
          {hint}
        </p>
      )}
    </div>
  );
}

function Tags() {
  const { doc, change, refused } = useEditor();
  const [text, setText] = useState("");
  const tags = doc.meta.tags;
  const add = () => {
    const tag = text.trim().toLowerCase().slice(0, LIMITS.tag);
    setText("");
    if (!tag || tags.includes(tag) || tags.length >= LIMITS.tags) return;
    change((d) => setMeta(d, { tags: [...d.meta.tags, tag] }));
  };
  return (
    <div className="grid content-start gap-1.5">
      <label htmlFor="viz-meta-tags" className="text-sm font-medium">
        Tags <span className="font-normal text-muted-foreground">({tags.length} of {LIMITS.tags})</span>
      </label>
      {tags.length > 0 && (
        <ul className="flex flex-wrap gap-1.5" aria-label="Tags">
          {tags.map((tag) => (
            <li key={tag} className="inline-flex items-center gap-1 rounded-full border border-border py-0.5 pr-1 pl-2.5 text-xs">
              {tag}
              <button type="button" aria-label={`Remove the tag ${tag}`} onClick={() => change((d) => setMeta(d, { tags: d.meta.tags.filter((t) => t !== tag) }))} className="rounded-full p-0.5 outline-none hover:bg-muted focus-visible:ring-2 focus-visible:ring-ring">
                <X className="size-3" aria-hidden />
              </button>
            </li>
          ))}
        </ul>
      )}
      <div className="flex gap-2">
        <Input
          id="viz-meta-tags"
          value={text}
          maxLength={LIMITS.tag}
          disabled={tags.length >= LIMITS.tags}
          placeholder="calm, night, bass"
          onChange={(e) => setText(e.target.value.replace(",", ""))}
          onKeyDown={(e) => {
            if (e.key === "Enter" || e.key === ",") {
              e.preventDefault();
              add();
            }
          }}
          aria-describedby="viz-meta-tags-hint"
        />
        <Button type="button" variant="outline" onClick={add} disabled={!text.trim() || tags.length >= LIMITS.tags}>
          Add
        </Button>
      </div>
      <p id="viz-meta-tags-hint" className="text-[0.8rem] text-muted-foreground">
        Words people find it by. Enter adds one.
      </p>
      <Refused messages={problemsAt(refused, "meta.tags")} />
    </div>
  );
}

export function DetailsTab({ facts, categories, extra }: { facts: FloorFacts; categories: readonly VizCategory[] | undefined; extra?: React.ReactNode }) {
  const { doc, change, refused } = useEditor();
  const meta = doc.meta;
  const set = (changes: Partial<PresetMeta>) => change((d) => setMeta(d, changes));
  const cats = categories?.length ? categories : CATEGORIES;
  const at = (key: string) => problemsAt(refused, `meta.${key}`);
  const below = <T extends string>(list: readonly T[], value: T, floor: T) => list.indexOf(value) < list.indexOf(floor);
  return (
    <div className="grid gap-8" data-testid="viz-edit-details">
      <Section title="About this preset">
        <div className="grid gap-4">
          <TextField id="viz-meta-name" label="Name" value={meta.name} max={LIMITS.name} onCommit={(name) => set({ name: name.trim() || meta.name })} problems={at("name")} />
          <TextField id="viz-meta-description" label="Description" value={meta.description} max={LIMITS.description} onCommit={(description) => set({ description })} problems={at("description")} long hint="One or two plain sentences: what one sees, and what the music does to it." />
          <div className="grid gap-4 sm:grid-cols-2">
            <div className="grid content-start gap-1.5">
              <label htmlFor="viz-meta-category" className="text-sm font-medium">
                Category
              </label>
              <SelectField id="viz-meta-category" value={meta.category} onValueChange={(category) => set({ category })} options={cats.map((c) => ({ value: c.id, label: c.label, description: c.description }))} />
              <Refused messages={at("category")} />
            </div>
            <TextField id="viz-meta-author" label="Author" value={meta.author} max={LIMITS.author} onCommit={(author) => set({ author: author.trim() })} problems={at("author")} optional hint="The name it is shared under." />
            <div className="grid content-start gap-1.5">
              <TextField id="viz-meta-license" label="License" value={meta.license} max={LIMITS.license} onCommit={(license) => set({ license: license.trim() })} problems={at("license")} optional />
              <div className="flex flex-wrap gap-1" role="group" aria-label="Usual licenses">
                {LICENSES.map((l) => (
                  <button key={l} type="button" onClick={() => set({ license: l })} aria-pressed={meta.license === l} className="rounded-full border border-border px-2 py-0.5 text-[0.7rem] outline-none hover:bg-muted focus-visible:ring-2 focus-visible:ring-ring aria-pressed:border-brand">
                    {l}
                  </button>
                ))}
              </div>
            </div>
            <TextField id="viz-meta-version" label="Version" value={meta.version} max={20} onCommit={(version) => set({ version: version.trim() || meta.version })} problems={at("version")} />
          </div>
          <Tags />
          {meta.based_on && (
            <p className="text-sm text-muted-foreground">
              Based on {meta.based_on.name}
              {meta.based_on.author ? ` by ${meta.based_on.author}` : ""}.
            </p>
          )}
        </div>
      </Section>

      <Section title="Flashing and motion" description="What people who avoid flashing or motion are told before it plays. It can't say less than what the preview works out.">
        <div className="grid gap-4 sm:grid-cols-2">
          <div className="grid content-start gap-1.5">
            <label htmlFor="viz-acc-flashing" className="text-sm font-medium">
              Flashing
            </label>
            <SelectField
              id="viz-acc-flashing"
              value={below(FLASHING, doc.accessibility.flashing, facts.floor.flashing) ? facts.floor.flashing : doc.accessibility.flashing}
              onValueChange={(flashing) => change((d) => setAccessibility(d, { flashing: flashing as Flashing }))}
              options={FLASHING.filter((f) => !below(FLASHING, f, facts.floor.flashing)).map((f) => ({ value: f, label: FLASHING_WORDS[f] }))}
              aria-describedby="viz-acc-flashing-why"
            />
            <p id="viz-acc-flashing-why" className="text-[0.8rem] text-muted-foreground">
              {facts.floor.flashing === "none" ? "Nothing in it flashes by itself." : `At least ${FLASHING_WORDS[facts.floor.flashing].toLowerCase()}: ${facts.flashing.join(" ")}`}
            </p>
          </div>
          <div className="grid content-start gap-1.5">
            <label htmlFor="viz-acc-motion" className="text-sm font-medium">
              Motion
            </label>
            <SelectField
              id="viz-acc-motion"
              value={below(MOTIONS, doc.accessibility.motion, facts.floor.motion) ? facts.floor.motion : doc.accessibility.motion}
              onValueChange={(motion) => change((d) => setAccessibility(d, { motion: motion as Motion }))}
              options={MOTIONS.filter((m) => !below(MOTIONS, m, facts.floor.motion)).map((m) => ({ value: m, label: MOTION_WORDS[m] }))}
              aria-describedby="viz-acc-motion-why"
            />
            <p id="viz-acc-motion-why" className="text-[0.8rem] text-muted-foreground">
              {facts.floor.motion === "still" ? "Nothing in it moves by itself." : `At least ${MOTION_WORDS[facts.floor.motion].toLowerCase()}: ${facts.motion.join(" ")}`}
            </p>
          </div>
        </div>
        <TextField id="viz-acc-note" label="A note about it" value={doc.accessibility.note ?? ""} max={LIMITS.note} onCommit={(note) => change((d) => setAccessibility(d, { note: note.trim() || undefined }))} problems={problemsAt(refused, "accessibility")} optional hint="For example: “Bright flashes on the drop.”" />
      </Section>
      {extra}
    </div>
  );
}
